"""Product amounts (attrs), rate-based times, scrap share and splitting by amount."""
import pytest

from factsimod.analytics.kpi import kpis, summarize_runs
from factsimod.engine.core import simulate
from factsimod.layout.validate import is_error, validate_layout
from factsimod.scenario.excel_io import export_excel, import_excel
from factsimod.scenario.models import (
    Arrival,
    CampaignItem,
    Dist,
    Machine,
    MachineType,
    Operation,
    Product,
    RunSettings,
    Scenario,
    attrs_from_text,
    attrs_to_text,
)


def _line(scrap=0.05, split="m/40", rate=16.0) -> Scenario:
    """Fabric rolls A (120 m) and B (80 m, same kg) on a cutting line that works at 16 m/min and trims
    `scrap`; the A rolls are then packed into bundles of 40 m."""
    return Scenario(
        machine_types=[MachineType(id="CUT"), MachineType(id="PACK")],
        machines=[Machine(id="C1", type="CUT", x=10, y=10, default_time=Dist(a=rate), rate_attr="m"),
                  Machine(id="PK1", type="PACK", x=20, y=10, default_time=Dist(a=1))],
        products=[Product(id="A", attrs={"m": 120.0, "kg": 30.0},
                          routing=[Operation(machine_type="CUT", scrap_rate=scrap)]),
                  Product(id="B", attrs={"m": 80.0, "kg": 30.0},
                          routing=[Operation(machine_type="CUT", scrap_rate=scrap)]),
                  Product(id="BDL", components={"A": 1}, output_per=split, routing=[Operation(machine_type="PACK")])],
        arrivals=[Arrival(product="A", interarrival=Dist(a=20), quantity=6, source_x=2, source_y=10),
                  Arrival(product="B", interarrival=Dist(a=20), quantity=6, source_x=2, source_y=12)],
        run=RunSettings(horizon=900, sink_x=30, sink_y=10))


def test_rate_time_is_amount_over_rate():
    df = simulate(_line()).log.to_frame()
    st = df[(df.entity == "C1") & (df.event == "start")]
    dur = {a["product"]: d for a, d in zip(st["attrs"], st.dur)}
    assert dur["A"] == pytest.approx(7.5) and dur["B"] == pytest.approx(5.0)


def test_amounts_are_kept_along_the_route_except_scrap():
    k = kpis(simulate(_line()))
    am = k["amounts"]
    assert am["attrs"] == ["m", "kg"]
    for n in ("m", "kg"):
        b = am["balance"][n]
        assert b["diff"] == pytest.approx(0.0, abs=1e-9) and b["wip"] == pytest.approx(0.0, abs=1e-9)
        assert b["scrap"] == pytest.approx(0.05 * b["made"]) and am["scrap_share"][n] == pytest.approx(0.05)
    assert am["balance"]["kg"]["made"] == pytest.approx(12 * 30)
    assert am["output_by_product"]["B"]["m"] == pytest.approx(6 * 80 * 0.95)
    no_scrap = kpis(simulate(_line(scrap=0.0)))["amounts"]
    assert no_scrap["output"]["kg"] == pytest.approx(360.0) and no_scrap["scrap"]["kg"] == 0.0


def test_split_by_amount_makes_full_parts_and_one_rest():
    res = simulate(_line())
    df = res.log.to_frame()
    pal = df[(df.event == "arrive") & (df["attrs"].apply(lambda a: a.get("product") == "BDL"))]
    first = pal[pal["attrs"].apply(lambda a: a["from"] == pal["attrs"].iloc[0]["from"])]
    m = [a["part_attrs"]["m"] for a in first["attrs"]]
    assert m == pytest.approx([40, 40, 120 * 0.95 - 80])  # 114 m -> 3 bundles
    kg = [a["part_attrs"]["kg"] for a in first["attrs"]]
    assert sum(kg) == pytest.approx(30 * 0.95) and kg[0] == pytest.approx(30 * 0.95 * 40 / 114)
    k = kpis(res)
    assert k["throughput_by_product"]["BDL"] == 18 and k["assembly"]["BDL"]["kits"] == 6


def test_generator_by_rate_and_no_amounts_means_no_new_keys():
    sc = Scenario(
        machine_types=[MachineType(id="GEN")],
        machines=[Machine(id="G1", type="GEN", x=6, y=10, generator=True, rate_attr="kg",
                          default_time=Dist(a=1200 / 60), campaign=[CampaignItem(product="P")])],  # 1200 kg/h
        products=[Product(id="P", attrs={"kg": 600.0}, routing=[Operation(machine_type="GEN")])],
        run=RunSettings(horizon=240, sink_x=20, sink_y=10))
    df = simulate(sc).log.to_frame()
    st = df[(df.entity == "G1") & (df.event == "start")]
    assert st.dur.iloc[0] == pytest.approx(30.0)  # 600 kg at 1200 kg/h
    old = simulate(Scenario.load("scenarios/toy_line.json"))
    d = old.log.to_frame()
    assert not d["attrs"].apply(lambda a: "part_attrs" in a).any() and "amounts" not in kpis(old)
    assert d[d.event == "scrap"].empty


def test_checks_text_format_and_excel(tmp_path):
    assert attrs_from_text("kg=1,5; m:12.5") == {"kg": 1.5, "m": 12.5}
    assert attrs_to_text({"kg": 1.5, "m": 12.5}) == "kg=1.5; m=12.5"
    with pytest.raises(ValueError, match="output_per must look like"):
        Product(id="X", components={"A": 1}, output_per="m/0")
    with pytest.raises(ValueError, match="not both"):
        Product(id="X", components={"A": 1}, output_per="m/40", output_qty=2)
    with pytest.raises(ValueError, match="scrap_rate"):
        Operation(machine_type="M", scrap_rate=1.0)
    sc = _line()
    sc.products[1].attrs = {"kg": 30.0}  # B lost its m: the rate machine cannot time it
    errs = [w for w in validate_layout(sc) if is_error(w)]
    assert any("C1 works by m " in w and "B" in w for w in errs)
    with pytest.raises(ValueError, match="has no attribute m$"):
        simulate(sc)
    sc = _line()
    p = tmp_path / "a.xlsx"
    export_excel(sc, p)
    back = import_excel(p, base=Scenario())
    assert back.products == sc.products and back.machines[0].rate_attr == "m"


def test_replications_report_output_amounts():
    sc = _line()
    rows = [kpis(simulate(sc, seed=s)) for s in (1, 2)]
    rep = summarize_runs(rows)
    assert rep["output_m"][0] == pytest.approx(rows[0]["amounts"]["output"]["m"])
    from factsimod.ui.replay import Replay
    rp = Replay(simulate(sc))
    assert rp.amounts(0.0) == {"m": 0.0, "kg": 0.0} and rp.amounts(900)["kg"] == pytest.approx(360 * 0.95)
    assert rp.amounts(900, "scrap")["kg"] == pytest.approx(360 * 0.05)
