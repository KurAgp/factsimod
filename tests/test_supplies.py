"""Consumables (Supply) - use while working, reorder point, delivery trips, stock-outs."""
import math

import pytest
from test_amounts import _line

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.layout.validate import is_error, validate_layout
from factsimod.scenario.excel_io import export_excel, import_excel
from factsimod.scenario.models import (
    CampaignItem,
    Dist,
    Machine,
    MachineType,
    MoverPool,
    Operation,
    Product,
    RunSettings,
    Scenario,
    Supply,
    TransportRule,
    WorkerPool,
)


def supply_line(unit=2.0, reorder=1.0, initial=3.0, rule=True, driver=False, use_attr="m", use_per=0.03):
    """The amounts line; the cutter uses 0.03 labels rolls per m from a depot 12 m away; a forklift delivers."""
    sc = _line()
    sc.layout.height = 25
    sc.supplies = [Supply(item="LABELS", machine="C1", use_attr=use_attr, use_per=use_per, unit_qty=unit,
                          reorder_point=reorder, initial=initial, source_x=2, source_y=22)]
    if rule:
        sc.movers.append(MoverPool(id="FL", kind="forklift", speed=80, home_x=20, home_y=15,
                                   driver_skill="forklift" if driver else None))
        if driver:
            sc.workers.append(WorkerPool(id="DRV", skill="forklift", home_x=20, home_y=14))
        sc.transport.append(TransportRule(start="LABELS", end="*", movers={"FL": 1}, priority=2 if driver else 0))
    return Scenario.model_validate(sc.model_dump())


def test_deliveries_match_use_over_delivery_size():
    k = kpis(simulate(supply_line()))
    v = k["supplies"]["LABELS@C1"]
    assert v["used"] == pytest.approx(6 * 120 * 0.03 + 6 * 80 * 0.03)  # 36 rolls
    assert abs(v["deliveries"] - v["used"] / 2.0) <= 1
    assert v["stock_end"] == pytest.approx(3.0 + 2.0 * v["deliveries"] - v["used"]) and v["stock_end"] >= 0
    assert v["by_mover"] == {"FL": v["deliveries"]} and "LABELS>C1" in k["transport"]["legs"]


def test_no_stock_out_means_no_starved_and_jobs_wait_when_short():
    big = kpis(simulate(supply_line(initial=1000)))["supplies"]["LABELS@C1"]
    assert big["deliveries"] == 0 and big["stock_out_min"] == 0 and big["stock_outs"] == 0
    ahead = kpis(simulate(supply_line(unit=10, reorder=8, initial=18)))["supplies"]["LABELS@C1"]
    assert ahead["deliveries"] > 0 and ahead["stock_outs"] == 0  # ordered early enough
    res = simulate(supply_line(unit=2, reorder=0, initial=0))  # nothing in stock: every job waits for labels
    df = res.log.to_frame()
    st = df[(df.entity == "C1") & (df.event == "starved")]
    assert len(st) > 0 and all(a["reason"] == "supply" and a["item"] == "LABELS" for a in st["attrs"])
    stock = 0.0  # replay the stock from the log: it never goes below zero
    for r in df[df["attrs"].apply(lambda a: "use" in a or "supply" in a)].sort_values("t", kind="stable").itertuples():
        if r.event == "arrive":
            continue
        stock += r.attrs["qty"] if r.event == "consume" else -r.attrs["use"]["LABELS"]
        assert stock >= -1e-9
    k = kpis(res)
    assert k["supplies"]["LABELS@C1"]["stock_out_min"] > 0 and k["machine_not_ready"]["C1"] == 0


def test_deliveries_by_driven_vehicle_and_per_part_use_on_a_generator():
    k = kpis(simulate(supply_line(driver=True)))
    assert k["supplies"]["LABELS@C1"]["deliveries"] > 0 and k["transport"]["tasks"]
    sc = Scenario(
        machine_types=[MachineType(id="GEN")],
        machines=[Machine(id="G1", type="GEN", x=6, y=10, generator=True, default_time=Dist(a=10),
                          campaign=[CampaignItem(product="T")])],
        products=[Product(id="T", routing=[Operation(machine_type="GEN")])],
        supplies=[Supply(item="CORE", machine="G1", use_per=1, unit_qty=5, reorder_point=0, initial=5,
                         source_x=2, source_y=2)],
        run=RunSettings(horizon=200, sink_x=20, sink_y=10))
    v = kpis(simulate(sc))["supplies"]["CORE@G1"]
    assert v["used"] == 20 and v["deliveries"] == math.ceil((20 - 5) / 5) + 1  # one core per fill, 5 per delivery
    # (+1: the last fill empties the stock, which orders the next delivery)


def test_checks_excel_and_old_scenarios(tmp_path):
    bad = supply_line().model_dump()
    bad["supplies"][0]["machine"] = "NOPE"
    with pytest.raises(ValueError, match="unknown machine NOPE"):
        Scenario.model_validate(bad)
    bad["supplies"][0].update(machine="C1", item="A")
    bad["transport"] = []
    with pytest.raises(ValueError, match="already a machine, type or product"):
        Scenario.model_validate(bad)
    w = validate_layout(supply_line())
    assert not any("matches no leg" in x for x in w), w
    sc = supply_line()
    sc.supplies[0].source_x = 99
    assert any(is_error(x) and "depot" in x for x in validate_layout(sc))
    sc = supply_line(use_attr="litre")
    assert any("per litre" in x for x in validate_layout(sc))
    sc = supply_line()
    p = tmp_path / "s.xlsx"
    export_excel(sc, p)
    assert import_excel(p, base=Scenario()).supplies == sc.supplies
    old = simulate(Scenario.load("scenarios/toy_line.json"))
    assert "supplies" not in kpis(old) and not old.log.to_frame()["attrs"].apply(lambda a: "use" in a).any()
