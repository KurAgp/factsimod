"""Scrap bins, setup scrap, bin processing and the exit at a collection area (Product.sink)."""
import itertools

import pytest
from test_amounts import _line

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.layout.validate import transport_legs, validate_layout
from factsimod.scenario.excel_io import export_excel, import_excel
from factsimod.scenario.models import (
    Dist,
    Machine,
    MachineType,
    MoverPool,
    Operation,
    Product,
    Scenario,
    TransportRule,
    WipArea,
)


def scrap_line(scrap=0.05, setup=None, bin_route=True) -> Scenario:
    """The amounts line; cutting scrap fills a 4 kg bin; a forklift takes full bins to a scrap processing station
    (0.5 kg/min) and from there to the collection area RAW, where they leave the system."""
    sc = _line(scrap=scrap)
    sc.layout.wip_areas.append(WipArea(id="RAW", x=4, y=18, w=3, h=2))
    sc.machine_types.append(MachineType(id="REC"))
    sc.machines.append(Machine(id="R1", type="REC", x=14, y=18, default_time=Dist(a=0.5), rate_attr="kg"))
    pr = sc.machines[0]
    pr.scrap_bin, pr.scrap_product, pr.setup_scrap = "kg/4", "BIN", setup or {}
    sc.products.append(Product(id="BIN", routing=[Operation(machine_type="REC")] if bin_route else [], sink="RAW"))
    sc.movers.append(MoverPool(id="FL", kind="forklift", speed=80, home_x=20, home_y=15))
    sc.transport += [TransportRule(start="C1", end="REC", movers={"FL": 1}),
                     TransportRule(start="REC", end="SINK", movers={"FL": 1})]
    return Scenario.model_validate(sc.model_dump())


def test_mass_balance_made_is_good_plus_scrap():
    k = kpis(simulate(scrap_line(setup={"kg": 2.0, "m": 5})))
    am = k["amounts"]
    for n in ("kg", "m"):
        b = am["balance"][n]
        assert b["wip"] == pytest.approx(0.0, abs=1e-9)
        assert b["made"] == pytest.approx(b["out"] + b["scrap"], abs=1e-9)  # produced = good + scrap
    bins = am["bins"]["C1"]
    in_bin = bins["in_bin_end"]["kg"]
    assert am["recycled"]["kg"] + in_bin == pytest.approx(am["balance"]["kg"]["scrap"])  # scrap = bins + rest
    assert bins["bins"] == int(am["balance"]["kg"]["scrap"] // 4) and in_bin < 4
    assert k["throughput_by_product"] == {"BDL": 18, "B": 6}  # full bins are no product


def test_bins_go_to_the_recycling_station_and_leave_at_the_raw_material_area():
    res = simulate(scrap_line())
    df = res.log.to_frame()
    arr = df[(df.event == "arrive") & df["attrs"].apply(lambda a: "bin" in a)]
    assert len(arr) == int(12 * 30 * 0.05 // 4)
    assert all(a["part_attrs"]["kg"] == pytest.approx(4.0) for a in arr["attrs"])
    pid = arr.entity.iloc[0]
    ev = df[df.entity == pid]
    rec = ev[(ev.event == "start") & (ev["loc"] == "R1")]
    assert rec.dur.iloc[0] == pytest.approx(4.0 / 0.5)  # the station works at 0.5 kg/min
    picks = ev[ev.event == "pickup"]["attrs"]
    assert [a["leg"] for a in picks] == ["C1>R1", "R1>RAW"] and all(a["mover"] == "FL-1" for a in picks)
    ex = ev[ev.event == "exit"].iloc[0]
    assert (ex.x0, ex.y0) == (5.5, 19.0) and ex["attrs"]["at"] == "RAW"
    k = kpis(res)
    assert k["machine_utilisation"]["R1"] > 0 and {"C1>R1", "R1>RAW"} <= set(k["transport"]["legs"])


def test_setup_scrap_on_each_product_change():
    df = simulate(scrap_line(scrap=0.0, setup={"kg": 2.0})).log.to_frame()
    st = df[(df.entity == "C1") & (df.event == "start")]
    prods = [a["product"] for a in st["attrs"]]
    changes = sum(a != b for a, b in itertools.pairwise(prods))
    sc_ev = df[df.event == "scrap"]
    assert changes > 0 and len(sc_ev) == changes and all(a["setup"] for a in sc_ev["attrs"])


def test_no_scrap_gives_the_old_run():
    plain = simulate(_line(scrap=0.0)).log.to_frame()
    sc = scrap_line(scrap=0.0)
    sc.movers, sc.transport = [], []
    sc.products = [p for p in sc.products if p.id != "BIN"]
    sc.machines = [m.model_copy(update={"scrap_bin": None, "scrap_product": None}) for m in sc.machines]
    with_bin = scrap_line(scrap=0.0)
    assert simulate(with_bin).log.to_frame().query("event == 'scrap'").empty
    a = plain.drop(columns="attrs").reset_index(drop=True)
    b = simulate(sc).log.to_frame().drop(columns="attrs").reset_index(drop=True)
    assert a.equals(b)  # a scrap processing station and area that get nothing change nothing


def test_checks_legs_and_excel(tmp_path):
    with pytest.raises(ValueError, match="scrap_bin must look like"):
        Machine(id="M", type="T", x=0, y=0, scrap_bin="kg", scrap_product="BIN")
    with pytest.raises(ValueError, match="needs both"):
        Machine(id="M", type="T", x=0, y=0, scrap_bin="kg/1")
    bad = scrap_line().model_dump()
    bad["products"][-1]["sink"] = "NOWHERE"
    with pytest.raises(ValueError, match="sink NOWHERE is no machine or WIP area"):
        Scenario.model_validate(bad)
    sc = scrap_line()
    assert sc.attr_names("BIN") == {"m", "kg"} and ("CUT", "REC") in transport_legs(sc)
    w = validate_layout(sc)
    assert not any("RAW feeds no machine" in x or "matches no leg" in x or "works by" in x for x in w), w
    sc = scrap_line(setup={"kg": 2.0}, bin_route=False)  # bins go straight to the recycling area
    p = tmp_path / "b.xlsx"
    export_excel(sc, p)
    back = import_excel(p, base=Scenario())
    assert back.machines[0].scrap_bin == "kg/4" and back.machines[0].setup_scrap == {"kg": 2.0}
    assert next(q for q in back.products if q.id == "BIN").sink == "RAW"
    df = simulate(back).log.to_frame()
    bins = df[(df.event == "arrive") & df["attrs"].apply(lambda a: "bin" in a)].entity
    ex = df[(df.event == "exit") & df.entity.isin(bins)]
    assert len(bins) > 0 and len(ex) == len(bins) and all(a["at"] == "RAW" for a in ex["attrs"])
