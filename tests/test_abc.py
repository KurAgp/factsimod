"""Time-driven activity based costing (ABC) from the event log."""
import pytest

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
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
)


def _line(products=("P",), goto=None, setup=None, horizon=600.0, iat=10.0) -> Scenario:
    """Serial line A -> B, 4 min each, 60 per machine hour (= 1 per minute)."""
    prods = []
    for p in products:
        ops = [Operation(machine_type="A", skill="op"), Operation(machine_type="B")]
        if goto:
            ops[1].goto = goto
        prods.append(Product(id=p, routing=ops, cost=2.0))
    return Scenario(
        machine_types=[MachineType(id="A", cost_hour=60.0), MachineType(id="B", cost_hour=60.0)],
        machines=[Machine(id="A1", type="A", x=8, y=10, default_time=Dist(kind="const", a=4.0), setup_time=setup),
                  Machine(id="B1", type="B", x=16, y=10, default_time=Dist(kind="const", a=4.0))],
        workers=[WorkerPool(id="W", skill="op", count=1, cost_hour=30.0, x=8, y=8)],
        products=prods,
        arrivals=[Arrival(product=p, interarrival=Dist(kind="const", a=iat * len(products)), source_x=2,
                          source_y=10) for p in products],
        run=RunSettings(horizon=horizon, warmup=60.0, sink_x=24, sink_y=10))


def test_unit_cost_is_resource_time_times_rate():
    k = kpis(simulate(_line()))
    g = k["abc"]["products"]["P"]
    u = g["unit_activities"]
    assert u["process"] == pytest.approx(8.0)  # 4 + 4 min at 1 per minute
    assert u["labour"] == pytest.approx(2.0)  # 4 min at A1 at 0.5 per minute
    assert u["material"] == pytest.approx(2.0)
    assert g["unit_cost"] == pytest.approx(12.0)
    assert g["units"] == k["throughput"]
    # the line is idle most of the time: the average per part carries that idle capacity, ABC does not
    assert k["abc"]["average_per_part"] > g["unit_cost"]


def test_reconciliation_adds_up():
    sc = _line(products=("P", "Q"), setup=Dist(kind="const", a=3.0))
    sc.run.wip_cost_hour = 6.0
    k = kpis(simulate(sc))
    a, c = k["abc"], k["cost"]
    assert a["finished"] + a["unfinished"] + a["support"] + a["unallocated"] == pytest.approx(
        c["total"] - c["wip_holding"])
    assert a["unallocated"] > 0 and a["unfinished"] >= 0


def test_setup_is_its_own_activity_and_logged():
    res = simulate(_line(products=("P", "Q"), setup=Dist(kind="const", a=3.0)))
    df = res.log.to_frame()
    st = df[(df.event == "start") & (df.etype == "machine") & (df.entity == "A1")]
    with_setup = st[st["attrs"].apply(lambda a: "setup" in a)]
    assert len(with_setup) > 5 and (with_setup.dur == 7.0).all()  # 4 min work + 3 min setup in the job
    k = kpis(res)
    for g in k["abc"]["products"].values():
        assert g["unit_activities"]["setup"] == pytest.approx(3.0, rel=0.1)  # P, Q alternate: a setup per part
        assert g["unit_activities"]["process"] == pytest.approx(8.0)


def test_rework_visits_are_rework_cost():
    k = kpis(simulate(_line(goto={1: 0.3}, horizon=3000.0, iat=15.0)))
    g = k["abc"]["products"]["P"]
    assert g["unit_activities"]["process"] == pytest.approx(8.0)  # first pass only
    revisits = g["unit_activities"]["rework"] / (8.0 + 2.0)  # A + B and the worker at A per loop
    assert 0.2 < revisits < 0.6


def test_wip_waiting_is_beside_not_in_abc():
    sc = _line()
    base = kpis(simulate(sc))["abc"]["products"]["P"]
    sc.run.wip_cost_hour = 60.0
    g = kpis(simulate(sc))["abc"]["products"]["P"]
    assert g["unit_cost"] == pytest.approx(base["unit_cost"])
    assert g["unit_wait"] > 8.0  # >= 8 min processing + travel, at 1 per minute
    assert base["unit_wait"] == 0.0


def test_transport_trips_and_assembly_roll_up():
    sc = Scenario.load("scenarios/transport_line.json")
    for v in sc.movers:
        v.cost_hour = 30.0
    res = simulate(sc)
    df = res.log.to_frame()
    pk = df[df.event == "pickup"]
    loaded = df[(df.etype == "mover") & (df.event == "move") & df["attrs"].apply(lambda a: a.get("load", 0) > 0)]
    for r in loaded.itertuples():  # every loaded trip names exactly the parts it carries
        ps = pk[pk["attrs"].apply(lambda a, t=r.attrs["trip"]: a.get("trip") == t)]
        assert len(ps) == r.attrs["load"] and {a["mover"] for a in ps["attrs"]} == {r.entity}
    abc = kpis(res)["abc"]
    assert all(g["unit_activities"]["transport"] > 0 for g in abc["products"].values())
    sc = Scenario.load("scenarios/assembly_line.json")
    for t in sc.machine_types:
        t.cost_hour = 60.0
    k = kpis(simulate(sc))
    g = k["abc"]["products"]["PACK6"]
    pack = k["abc"]["average_per_part"]  # sanity: same order of magnitude as the average
    assert g["unit_activities"]["process"] > 6 and 0 < g["unit_cost"] < 2 * pack  # incl. six panels' cutting, sewing


def test_orders_get_abc_cost():
    sc = _line(iat=1000.0, horizon=400.0)
    sc.arrivals = [Arrival(product="P", interarrival=Dist(kind="const", a=0), quantity=5, order="O1", start=60,
                           source_x=2, source_y=10)]
    k = kpis(simulate(sc))
    o = k["abc"]["orders"]["O1"]
    assert o["units"] == 5 and o["unit_cost"] == pytest.approx(12.0, abs=0.05)  # + the worker's walk to A1


def test_no_cost_no_abc():
    sc = _line()
    for t in sc.machine_types:
        t.cost_hour = 0.0
    sc.workers[0].cost_hour = 0.0
    sc.products[0].cost = 0.0
    assert "abc" not in kpis(simulate(sc))
