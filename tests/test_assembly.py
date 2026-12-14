"""Assembly / kitting / splitting (bill of materials)."""
import pandas as pd
import pytest

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.layout.validate import validate_bom
from factsimod.scenario.excel_io import ExcelFormatError, export_excel, import_excel
from factsimod.scenario.models import (
    Arrival,
    Dist,
    Layout,
    Machine,
    MachineType,
    Operation,
    Product,
    RunSettings,
    Scenario,
    WipArea,
)
from factsimod.ui.replay import Replay


def c(a):
    return Dist(kind="const", a=a)


def base(products, arrivals, machines=None, areas=(), horizon=240):
    return Scenario(
        layout=Layout(width=30, height=16, wip_areas=list(areas)),
        machine_types=[MachineType(id=t) for t in ("CUT", "SEW", "ASM")],
        machines=machines or [Machine(id="CUT-1", type="CUT", x=6, y=12, default_time=c(1)),
                              Machine(id="SEW-1", type="SEW", x=6, y=5, default_time=c(1)),
                              Machine(id="ASM-1", type="ASM", x=20, y=8, default_time=c(3))],
        products=products, arrivals=arrivals,
        run=RunSettings(horizon=horizon, sink_x=29, sink_y=8))


def frame(sc, seed=None):
    df = simulate(sc, seed).log.to_frame()
    df["product"] = df["attrs"].apply(lambda a: a.get("product"))
    return df


def count(df, event, product=None):
    s = df[(df.etype == "part") & (df.event == event)]
    return int((s["product"] == product).sum()) if product else len(s)


# ------------------------------------------------------------------ same units
def test_six_identical_parts_make_one():
    sc = base([Product(id="A", routing=[Operation(machine_type="CUT")]),
               Product(id="BOX", routing=[Operation(machine_type="ASM")], components={"A": 6})],
              [Arrival(product="A", interarrival=c(1), source_x=1, source_y=12)])
    df = frame(sc)
    boxes = count(df, "arrive", "BOX")
    assert boxes > 10
    assert count(df, "consume", "A") == 6 * boxes
    # every consume names the box it went into and each box is made of exactly 6 A's
    into = df[df.event == "consume"]["attrs"].apply(lambda a: a["into"][0])
    assert set(into.value_counts()) == {6}
    # components disappear from the replay once consumed
    rp = Replay(simulate(sc))
    pid = df[df.event == "consume"].entity.iloc[0]
    t_c = df[(df.event == "consume") & (df.entity == pid)].t.iloc[0]
    assert rp.position(pid, t_c + 0.01) is None


def test_conservation_of_parts():
    """arrived = exited + consumed + still in the system, for every product."""
    sc = base([Product(id="A", routing=[Operation(machine_type="CUT")]),
               Product(id="B", routing=[Operation(machine_type="SEW")]),
               Product(id="K", routing=[Operation(machine_type="ASM")], components={"A": 2, "B": 1})],
              [Arrival(product="A", interarrival=Dist(kind="exp", a=1.0), source_x=1, source_y=12),
               Arrival(product="B", interarrival=Dist(kind="exp", a=2.5), source_x=1, source_y=5)])
    res = simulate(sc)
    df = res.log.to_frame()
    k = kpis(res)
    p = df[df.etype == "part"]
    n = lambda e: int((p.event == e).sum())  # noqa: E731
    assert k["wip_end"] == n("arrive") - n("exit") - n("consume")
    assert k["wip_end"] >= 0
    rp = Replay(res)
    assert rp.wip(res.horizon) == k["wip_end"]


# ------------------------------------------------------- different units / lines
def test_different_components_from_different_machines():
    sc = base([Product(id="LEG", routing=[Operation(machine_type="CUT")]),
               Product(id="TOP", routing=[Operation(machine_type="SEW")]),
               Product(id="TABLE", routing=[Operation(machine_type="ASM")], components={"LEG": 4, "TOP": 1})],
              [Arrival(product="LEG", interarrival=c(1), source_x=1, source_y=12),
               Arrival(product="TOP", interarrival=c(4), source_x=1, source_y=5)])
    df = frame(sc)
    tables = count(df, "arrive", "TABLE")
    assert tables > 20
    assert count(df, "consume", "LEG") == 4 * tables and count(df, "consume", "TOP") == tables
    # legs were cut on CUT-1 and tops sewn on SEW-1 before assembly
    starts = df[(df.etype == "part") & (df.event == "start")]
    assert set(starts[starts["product"] == "LEG"]["loc"]) == {"CUT-1"}
    assert set(starts[starts["product"] == "TOP"]["loc"]) == {"SEW-1"}
    assert set(starts[starts["product"] == "TABLE"]["loc"]) == {"ASM-1"}
    k = kpis(simulate(sc))
    assert k["throughput_by_product"] == {"TABLE": k["throughput"]}
    comps = k["assembly"]["TABLE"]["components"]
    assert comps["LEG"]["limiting"] + comps["TOP"]["limiting"] == k["assembly"]["TABLE"]["kits"]


def test_purchased_part_and_assembly_waits_for_slowest():
    sc = base([Product(id="A", routing=[Operation(machine_type="CUT")]),
               Product(id="CARTON"),  # no routing: straight to assembly
               Product(id="BOX", routing=[Operation(machine_type="ASM")], components={"A": 1, "CARTON": 1})],
              [Arrival(product="A", interarrival=c(1), source_x=1, source_y=12),
               Arrival(product="CARTON", interarrival=c(10), source_x=1, source_y=2)])
    k = kpis(simulate(sc))
    comps = k["assembly"]["BOX"]["components"]
    assert comps["CARTON"]["limiting"] > 0.8 * k["assembly"]["BOX"]["kits"]  # cartons are the bottleneck
    assert comps["A"]["wait_mean"] > comps["CARTON"]["wait_mean"]  # A's wait for cartons
    assert 20 <= k["throughput"] <= 24  # one box per carton (240 min / 10)


# ------------------------------------------------------------ split and multi-level
def test_split_one_into_six_and_multi_level():
    sc = base([Product(id="ROLL"),
               Product(id="PIECE", routing=[Operation(machine_type="CUT"), Operation(machine_type="SEW")],
                       components={"ROLL": 1}, output_qty=6),
               Product(id="PACK", routing=[Operation(machine_type="ASM")], components={"PIECE": 3})],
              [Arrival(product="ROLL", interarrival=c(10), source_x=1, source_y=12)])
    df = frame(sc)
    rolls = count(df, "consume", "ROLL")
    assert count(df, "arrive", "PIECE") == 6 * rolls
    assert count(df, "consume", "PIECE") == 3 * count(df, "arrive", "PACK")
    # lead time of a PACK starts at its first roll's arrival
    arr = df[(df.event == "arrive") & (df["product"] == "PACK")]
    assert all(a["born"] < t for a, t in zip(arr["attrs"], arr.t))


def test_kit_buffer_limits_lanes_and_blocks_feeder():
    sc = base([Product(id="A", routing=[Operation(machine_type="CUT")]),
               Product(id="B", routing=[Operation(machine_type="SEW")]),
               Product(id="K", routing=[Operation(machine_type="ASM")], components={"A": 2, "B": 1}, kit_buffer=2)],
              [Arrival(product="A", interarrival=c(1), source_x=1, source_y=12),
               Arrival(product="B", interarrival=c(8), source_x=1, source_y=5)])
    res = simulate(sc)
    rp = Replay(res)
    worst = max(rp.kit_status(t).get("ASM-1", {}).get("A", 0) for t in range(0, 240, 2))
    assert worst <= 2 * 2  # lane capacity = qty x kit_buffer
    assert kpis(res)["machine_blocked"]["CUT-1"] > 0.3  # the too-fast feeder is blocked


def test_no_deadlock_with_small_wip_area():
    """A WIP area smaller than a kit must not stop the assembly (lanes, not the area, block)."""
    area = WipArea(id="W", x=17, y=3, w=1.4, h=1.4, machines=["ASM-1"])  # 4 slots < kit of 6+1
    sc = base([Product(id="A", routing=[Operation(machine_type="CUT")]),
               Product(id="B", routing=[Operation(machine_type="SEW")]),
               Product(id="K", routing=[Operation(machine_type="ASM")], components={"A": 6, "B": 1})],
              [Arrival(product="A", interarrival=c(0.5), source_x=1, source_y=12),
               Arrival(product="B", interarrival=c(3), source_x=1, source_y=5)], areas=[area])
    k = kpis(simulate(sc))
    assert k["throughput"] > 35  # CUT-1 (1 A/min) limits to ~40 kits in 240 min - no deadlock
    assert k["wip_areas"]["W"]["max"] <= 4
    assert any("less than one K kit" in w for w in validate_bom(sc))


def test_parallel_assembly_machines_share_the_work():
    ms = [Machine(id="CUT-1", type="CUT", x=6, y=12, default_time=c(0.5)),
          Machine(id="ASM-1", type="ASM", x=20, y=12, default_time=c(6)),
          Machine(id="ASM-2", type="ASM", x=20, y=4, default_time=c(6))]
    sc = base([Product(id="A", routing=[Operation(machine_type="CUT")]),
               Product(id="K", routing=[Operation(machine_type="ASM")], components={"A": 3})],
              [Arrival(product="A", interarrival=c(0.75), source_x=1, source_y=12)], machines=ms)
    df = frame(sc)
    made = df[(df.event == "arrive") & (df["product"] == "K")]["loc"].value_counts()
    assert set(made.index) == {"ASM-1", "ASM-2"} and made.min() > 10


# ------------------------------------------------------------------ validation
@pytest.mark.parametrize("products, arrivals, msg", [
    ([Product(id="A"), Product(id="K", components={"A": 1})], ["A"], "needs a routing"),
    ([Product(id="A"), Product(id="K", routing=[Operation(machine_type="ASM")], components={"A": 1})],
     ["A", "K"], "remove its arrivals"),
    ([Product(id="K", routing=[Operation(machine_type="ASM")], components={"X": 1})], [], "unknown component"),
    ([Product(id="K", routing=[Operation(machine_type="ASM")], components={"K": 1})], [], "own component"),
    ([Product(id="A"), Product(id="K", routing=[Operation(machine_type="ASM")], components={"A": 0})], ["A"], ">= 1"),
    ([Product(id="A"), Product(id="K1", routing=[Operation(machine_type="ASM")], components={"A": 1}),
      Product(id="K2", routing=[Operation(machine_type="ASM")], components={"A": 1})], ["A"], "both"),
    ([Product(id="K1", routing=[Operation(machine_type="ASM")], components={"K2": 1}),
      Product(id="K2", routing=[Operation(machine_type="ASM")], components={"K1": 1})], [], "cycle"),
    ([Product(id="A", output_qty=3)], ["A"], "need a bill of materials"),
])
def test_bom_validation(products, arrivals, msg):
    with pytest.raises(ValueError, match=msg):
        base(products, [Arrival(product=a, interarrival=c(1)) for a in arrivals])


def test_soft_warnings_for_supply():
    sc = base([Product(id="A", routing=[Operation(machine_type="CUT")]), Product(id="B"),
               Product(id="K", routing=[Operation(machine_type="ASM")], components={"A": 1, "B": 1})],
              [Arrival(product="A", interarrival=c(1))])
    assert any("B is never supplied" in w for w in validate_bom(sc))
    sc.arrivals.append(Arrival(product="B", interarrival=c(5)))
    assert any("A will pile up" in w for w in validate_bom(sc))


def test_old_scenarios_unchanged():
    sc = Scenario.load("scenarios/toy_line.json")
    k = kpis(simulate(sc))
    assert k["assembly"] == {} and k["throughput"] > 0


# ------------------------------------------------------------------ demo and Excel
def test_demo_scenario_runs():
    sc = Scenario.load("scenarios/assembly_line.json")
    k = kpis(simulate(sc))
    a = k["assembly"]
    assert a["PANEL"]["made"] == 6 * a["PANEL"]["components"]["FABRIC"]["used"]
    assert a["PACK6"]["kits"] > 30 and k["throughput_by_product"]["PACK6"] > 30


def test_bom_excel_roundtrip(tmp_path):
    sc = Scenario.load("scenarios/assembly_line.json")
    p = tmp_path / "asm.xlsx"
    export_excel(sc, p)
    bom = pd.read_excel(p, sheet_name="BOM")
    assert len(bom) == 4 and set(bom.columns) >= {"product", "component", "qty", "output_qty", "kit_buffer"}
    sc2 = import_excel(p, base=Scenario())
    assert sc2.model_dump(exclude={"name", "buffers"}) == sc.model_dump(exclude={"name", "buffers"})


def test_bom_excel_errors(tmp_path):
    sc = Scenario.load("scenarios/assembly_line.json")
    p = tmp_path / "bad.xlsx"
    export_excel(sc, p)
    x = pd.read_excel(p, sheet_name=None)
    x["BOM"].loc[1, "component"] = x["BOM"].loc[0, "component"]  # same component twice for PACK6? (row 3)
    x["BOM"].loc[2, "qty"] = 0
    with pd.ExcelWriter(p) as xw:
        for name, f in x.items():
            f.to_excel(xw, sheet_name=name, index=False)
    with pytest.raises(ExcelFormatError, match="Sheet 'BOM' row"):
        import_excel(p, base=Scenario())
