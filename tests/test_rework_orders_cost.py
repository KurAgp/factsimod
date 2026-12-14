"""Rework / branching, orders, interrupting failures and planned maintenance,
cost, OEE, bottleneck, results file naming."""
import pytest

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.scenario.excel_io import export_excel, import_excel
from factsimod.scenario.models import (
    Arrival,
    Dist,
    Machine,
    MachineType,
    Operation,
    Product,
    RunSettings,
    Scenario,
    WorkerPool,
    goto_from_text,
    goto_to_text,
)
from factsimod.ui.files import safe_stem


def _line(times=(4.0, 4.0), iat=5.0, horizon=600.0, goto=None, **mkw) -> Scenario:
    """Serial line A -> B with constant times; `mkw` go to machine A1."""
    ops = [Operation(machine_type="A"), Operation(machine_type="B")]
    if goto:
        ops[1].goto = goto
    return Scenario(
        machine_types=[MachineType(id="A"), MachineType(id="B")],
        machines=[Machine(id="A1", type="A", x=8, y=10, default_time=Dist(kind="const", a=times[0]), **mkw),
                  Machine(id="B1", type="B", x=16, y=10, default_time=Dist(kind="const", a=times[1]))],
        products=[Product(id="P", routing=ops)],
        arrivals=[Arrival(product="P", interarrival=Dist(kind="const", a=iat), source_x=2, source_y=10)],
        run=RunSettings(horizon=horizon, sink_x=24, sink_y=10))


def _ev(res, **eq):
    df = res.log.to_frame()
    for k, v in eq.items():
        df = df[df[k] == v]
    return df


# ------------------------------------------------------------------ rework / branching
def test_goto_text_round_trip():
    assert goto_from_text("1=0.05; 4=20%") == {1: 0.05, 4: 0.2}
    assert goto_to_text({1: 0.05, 4: 0.2}) == "1=0.05; 4=0.2"
    with pytest.raises(ValueError):
        goto_from_text("1")


def test_goto_validation():
    with pytest.raises(ValueError, match="routing has 2 steps"):
        _line(goto={3: 0.1})
    sc = _line().model_dump()
    sc["products"][0]["routing"][0]["goto"] = {2: 0.1}
    with pytest.raises(ValueError, match="normal next step"):
        Scenario.model_validate(sc)
    with pytest.raises(ValueError, match="add up to at most 1"):
        Operation(machine_type="A", goto={1: 0.7, 2: 0.5})


def test_rework_loop_counts_and_first_pass_yield():
    sc = _line(goto={1: 0.25}, iat=10.0, horizon=3000.0)
    res = simulate(sc)
    fin = _ev(res, etype="part", event="finish")
    sent = fin[fin["attrs"].apply(lambda a: a.get("next") == 1)]
    assert len(sent) > 20  # ~25 % of the parts inspected at B go back to A
    # a reworked part is processed at A again after B
    pid = sent.entity.iloc[0]
    locs = list(_ev(res, entity=pid, event="start")["loc"])
    assert locs[:3] == ["A1", "B1", "A1"]
    k = kpis(res)
    r = k["routing"]["P"]
    assert r["rework"] == len(sent) and r["moves"] == {"2>1": len(sent)}
    assert 0.6 < r["first_pass_yield"] < 0.9 and k["first_pass_yield"] == r["first_pass_yield"]
    assert k["oee"]["B1"]["quality"] < 0.9 and k["oee"]["A1"]["quality"] == 1.0


def test_no_goto_no_routing_kpi():
    k = kpis(simulate(_line()))
    assert "routing" not in k and "orders" not in k and "cost" not in k


# ------------------------------------------------------------------ orders
def test_orders_release_due_and_lateness():
    sc = _line(iat=1000.0, horizon=400.0)
    sc.arrivals = [Arrival(product="P", interarrival=Dist(kind="const", a=0), quantity=5, order="O1",
                           start=50, due=200, source_x=2, source_y=10),
                   Arrival(product="P", interarrival=Dist(kind="const", a=0), quantity=10, order="O2",
                           start=60, due=70, source_x=2, source_y=10),
                   Arrival(product="P", interarrival=Dist(kind="const", a=0), quantity=3, order="O2",
                           start=60, due=90, source_x=2, source_y=10)]
    res = simulate(sc)
    arr = _ev(res, event="arrive")
    assert set(arr.t) == {50.0, 60.0}
    k = kpis(res)
    o1, o2 = k["orders"]["O1"], k["orders"]["O2"]
    assert o1["qty"] == 5 and o1["done"] and o1["on_time"] and o1["completion"] < 200
    assert o2["qty"] == 13 and o2["due"] == 70 and o2["done"] and not o2["on_time"] and o2["lateness"] > 0
    assert k["orders_on_time_share"] == 0.5 and k["orders_late"] == 1 and k["orders_done"] == 2
    ex = _ev(res, event="exit")
    assert (ex["attrs"].apply(lambda a: a.get("order")) == "O2").sum() == 13


def test_order_follows_parts_into_assembly():
    sc = Scenario.load("scenarios/assembly_line.json")
    comps = [p for p in sc.products if not p.assembled and sc.parent_of(p.id)]
    arrs = [a for a in sc.arrivals if a.product in {c.id for c in comps}]
    for a in arrs:
        a.order, a.quantity = "K1", 30
    sc = Scenario.model_validate(sc.model_dump())
    res = simulate(sc)
    asm = _ev(res, event="arrive")
    tagged = asm[asm["attrs"].apply(lambda a: "from" in a and a.get("order") == "K1")]
    assert len(tagged) > 0  # assembled parts inherit the order of their components
    assert "K1" in kpis(res)["orders"]


def test_order_validation():
    with pytest.raises(ValueError, match="needs a quantity"):
        Arrival(product="P", interarrival=Dist(kind="exp", a=5), order="O")
    with pytest.raises(ValueError, match="needs an order id"):
        Arrival(product="P", interarrival=Dist(kind="exp", a=5), due=10)
    with pytest.raises(ValueError, match="needs a quantity"):
        Arrival(product="P", interarrival=Dist(kind="const", a=0))


# ------------------------------------------------------------------ preempt + maintenance
def test_preemptive_failure_splits_the_job():
    sc = _line(times=(30.0, 1.0), iat=40.0, horizon=2000.0, preempt=True,
               mtbf=Dist(kind="exp", a=50.0), mttr=Dist(kind="const", a=7.0))
    res = simulate(sc)
    st = _ev(res, etype="machine", event="start", entity="A1")
    res_ = st[st["attrs"].apply(lambda a: bool(a.get("resume")))]
    assert len(res_) > 3
    down = _ev(res, etype="machine", event="down", entity="A1")
    assert all(a.get("preempt") for a in down["attrs"])
    # no processing overlaps a repair, and every job still gets exactly its 30 minutes
    for d in down.itertuples():
        assert not any(s.t < d.t + d.dur - 1e-9 and s.t + s.dur > d.t + 1e-9 for s in st.itertuples())
    fin = _ev(res, etype="machine", event="finish", entity="A1")
    work = st.groupby(st["attrs"].apply(lambda a: a["part"])).dur.sum()
    assert work[list(fin["attrs"].apply(lambda a: a["part"]))].round(6).eq(30.0).all()


def test_non_preemptive_is_unchanged_default():
    a = simulate(_line(mtbf=Dist(kind="exp", a=50.0), mttr=Dist(kind="const", a=7.0)))
    st = _ev(a, etype="machine", event="start")
    assert not any(x.get("resume") for x in st["attrs"])


def test_planned_maintenance_takes_machine_off():
    sc = _line(horizon=1000.0, pm_every=240.0, pm_time=20.0)
    res = simulate(sc)
    off = _ev(res, event="off", entity="A1")
    assert len(off) == 4 and all(a["reason"] == "maintenance" for a in off["attrs"])
    assert all(240 * (i + 1) <= t < 240 * (i + 1) + 4 for i, t in enumerate(off.t))  # after the running job
    k = kpis(res)
    assert k["machine_maintenance"]["A1"] == pytest.approx(0.08, abs=1e-6)
    assert k["machine_available"]["A1"] == pytest.approx(0.92, abs=1e-6)
    with pytest.raises(ValueError, match="pm_time"):
        Machine(id="X", type="A", x=0, y=0, pm_every=10, pm_time=20)


# ------------------------------------------------------------------ OEE, bottleneck
def test_oee_and_bottleneck_on_a_serial_line():
    sc = _line(times=(3.0, 4.5), iat=5.0, horizon=2000.0, mtbf=Dist(kind="const", a=200.0),
               mttr=Dist(kind="const", a=20.0))
    k = kpis(simulate(sc))
    a, b = k["oee"]["A1"], k["oee"]["B1"]
    assert a["availability"] < 0.95 and b["availability"] == pytest.approx(1.0)
    assert b["performance"] > 0.85 and b["quality"] == 1.0
    assert a["oee"] == pytest.approx(a["availability"] * a["performance"] * a["quality"])
    bn = k["bottleneck"]
    assert bn["main"] == "B1" and bn["machines"]["B1"]["sole"] > bn["machines"]["A1"]["sole"]
    assert all(0 <= v["total"] <= 1 for v in bn["machines"].values())


# ------------------------------------------------------------------ cost
def test_cost_model():
    sc = _line(iat=5.0, horizon=600.0)
    sc.machine_types[0].cost_hour = 60.0
    sc.products[0].cost = 2.0
    sc.workers = [WorkerPool(id="W", skill="op", count=2, cost_hour=30.0)]
    sc.run.wip_cost_hour = 1.0
    k = kpis(simulate(sc))
    c = k["cost"]
    assert c["machines"] == pytest.approx(60.0 * 10)  # 10 h, one machine of type A
    assert c["people"] == pytest.approx(2 * 30.0 * 10)
    n_in = 600 // 5 - (1 if 600 % 5 == 0 else 0)
    assert c["material"] == pytest.approx(2.0 * n_in, abs=2.0)
    assert c["wip_holding"] == pytest.approx(k["wip_mean"] * 10)
    assert k["cost_per_part"] == pytest.approx(c["total"] / k["throughput"])


# ------------------------------------------------------------------ Excel + S8
def test_excel_round_trip_new_fields(tmp_path):
    sc = _line(goto={1: 0.1}, preempt=True, mtbf=Dist(kind="exp", a=60), mttr=Dist(kind="const", a=5),
               pm_every=300.0, pm_time=15.0)
    sc.machine_types[1].cost_hour = 12.5
    sc.products[0].cost = 3.0
    sc.run.wip_cost_hour = 0.5
    sc.arrivals.append(Arrival(product="P", interarrival=Dist(kind="const", a=0), quantity=4, order="O9",
                               start=30, due=90, source_x=2, source_y=10))
    sc = Scenario.model_validate(sc.model_dump())
    f = tmp_path / "v.xlsx"
    export_excel(sc, f)
    back = import_excel(f)
    for key in ("machine_types", "machines", "products", "arrivals", "run", "workers", "movers"):
        assert back.model_dump()[key] == sc.model_dump()[key], key


def test_safe_result_file_stem():
    assert safe_stem("Line 2/a") == "Line_2_a" and safe_stem("") == "scenario"
