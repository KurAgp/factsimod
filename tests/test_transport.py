"""Material handling: transfer batches, operators, handlers, forklifts, transport KPIs."""
import pandas as pd
import pytest

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.layout.validate import validate_transport
from factsimod.scenario.excel_io import export_excel, import_excel
from factsimod.scenario.models import (
    Arrival,
    Dist,
    Layout,
    Machine,
    MachineType,
    MoverPool,
    Operation,
    Product,
    RunSettings,
    Scenario,
    TransportRule,
)
from factsimod.ui.replay import Replay


def c(a):
    return Dist(kind="const", a=a)


def line(rules=(), movers=(), iat=1.5, sew_buf=None, horizon=240):
    return Scenario(
        layout=Layout(width=30, height=16),
        machine_types=[MachineType(id="CUT"), MachineType(id="SEW")],
        machines=[Machine(id="CUT-1", type="CUT", x=6, y=10, default_time=c(1)),
                  Machine(id="SEW-1", type="SEW", x=18, y=10, default_time=c(1.2), queue_capacity=sew_buf)],
        products=[Product(id="A", routing=[Operation(machine_type="CUT"), Operation(machine_type="SEW")])],
        arrivals=[Arrival(product="A", interarrival=c(iat), source_x=1, source_y=10)],
        movers=list(movers), transport=list(rules),
        run=RunSettings(horizon=horizon, sink_x=29, sink_y=10))


def frame(sc, seed=None):
    return simulate(sc, seed).log.to_frame()


def test_no_rules_is_unchanged_and_trivial_rule_too():
    """A SELF-only, batch-1 rule must behave exactly like having no rule (same event log)."""
    a = frame(line())
    b = frame(line(rules=[TransportRule(start="*", end="*")]))
    assert a.drop(columns="attrs").equals(b.drop(columns="attrs"))
    assert not (a.event == "pile_in").any()


def test_transfer_batch_moves_parts_together():
    sc = line(rules=[TransportRule(start="CUT", end="SEW", batch=10, movers={"SELF": 1})])
    df = frame(sc)
    picks = df[df.event == "pickup"]
    sizes = picks.groupby("t").size()
    assert set(sizes) == {10}  # every release is a full batch of 10
    # waiting on the pile: the first part of a batch waits ~9 inter-arrival times
    k = kpis(simulate(sc))
    assert k["transport"]["legs"]["CUT-1>SEW-1"]["wait_batch_mean"] > 4


def test_max_wait_sends_partial_batches():
    sc = line(rules=[TransportRule(start="CUT", end="SEW", batch=50, max_wait=20, movers={"SELF": 1})], iat=3)
    df = frame(sc)
    sizes = df[df.event == "pickup"].groupby("t").size()
    assert len(sizes) > 5 and sizes.max() < 50  # never reaches 50, released by the timer
    assert df[df.event == "exit"].shape[0] > 50


def test_operator_carries_and_machine_stops():
    sc = line(rules=[TransportRule(start="CUT", end="SEW", batch=5, movers={"OPERATOR": 1}, handling=1)])
    res = simulate(sc)
    df = res.log.to_frame()
    away = df[(df.etype == "machine") & (df.event == "away")]
    assert len(away) > 10 and (away.entity == "CUT-1").all()
    # the machine never processes while its operator is away
    starts = df[(df.etype == "machine") & (df.event == "start") & (df.entity == "CUT-1")]
    for a in away.itertuples():
        assert not ((starts.t > a.t + 1e-9) & (starts.t < a.t + a.dur - 1e-9)).any()
    k = kpis(res)
    assert k["machine_away"]["CUT-1"] > 0.02
    assert k["transport"]["movers"]["CUT-1-OP"]["trips"] == len(away[away.t >= 0])
    rp = Replay(res)
    a0 = away.iloc[0]
    assert rp.machine_state("CUT-1", a0.t + a0.dur / 2) == "away"
    assert rp.position("CUT-1-OP", a0.t + a0.dur / 2) is not None
    assert rp.position("CUT-1-OP", a0.t + a0.dur + 0.01) is None  # back at the machine: hidden


def test_forklift_capacity_splits_batch_and_measured_time():
    sc = line(rules=[TransportRule(start="SEW", end="SINK", batch=20, movers={"FL": 1}, time=c(3.0))],
              movers=[MoverPool(id="FL", kind="forklift", speed=100, capacity=8, home_x=25, home_y=3)])
    df = frame(sc)
    fl = df[(df.entity == "FL-1") & df["attrs"].apply(lambda a: a.get("load", 0) > 0)]
    loads = fl["attrs"].apply(lambda a: a["load"])
    assert set(loads) <= {8, 4} and 8 in set(loads)  # 20 = 8 + 8 + 4
    assert (fl.dur == 3.0).all()  # measured trip time replaces distance / speed
    # parts ride with the forklift: same duration, via = forklift
    rides = df[(df.etype == "part") & (df.event == "move") & df["attrs"].apply(lambda a: a.get("via") == "FL-1")]
    assert len(rides) == loads.sum() and (rides.dur == 3.0).all()


def test_mover_mix_shares():
    sc = line(rules=[TransportRule(start="CUT", end="SEW", batch=2, movers={"OPERATOR": 70, "H": 30})],
              movers=[MoverPool(id="H", speed=60, home_x=12, home_y=3)], iat=1.2, horizon=600)
    df = frame(sc)
    p = df[df.event == "pickup"].drop_duplicates("t")
    who = p["attrs"].apply(lambda a: a["role"]).value_counts(normalize=True)
    assert 0.55 < who["operator"] < 0.85 and 0.15 < who["handler"] < 0.45


def test_handler_waits_and_utilisation():
    sc = line(rules=[TransportRule(start="*", end="*", batch=4, movers={"H": 1}, handling=2)],
              movers=[MoverPool(id="H", speed=30, home_x=12, home_y=3)], iat=1.2)
    k = kpis(simulate(sc))
    h = k["transport"]["movers"]["H-1"]
    assert h["loaded_share"] > 0.3 and h["trips"] > 20
    assert abs(h["loaded_share"] + h["empty_share"] + h["idle_share"] - 1) < 1e-6
    legs = k["transport"]["legs"]
    assert legs["CUT-1>SEW-1"]["wait_mover_mean"] > 0  # one handler for three legs: batches wait for him
    assert legs["CUT-1>SEW-1"]["mean_min"] >= 2  # transport time includes load + unload (2 min)
    assert k["transport"]["total_min"] > 0 and k["transport"]["per_part_mean"] > 2


def test_batch_larger_than_buffer_never_deadlocks():
    sc = line(rules=[TransportRule(start="CUT", end="SEW", batch=10, movers={"H": 1})],
              movers=[MoverPool(id="H", speed=60, home_x=12, home_y=3)], sew_buf=3)
    k = kpis(simulate(sc))
    assert k["throughput"] > 120  # ~ 240 / 1.5 minus the pipeline
    assert any("larger than the room" in w for w in validate_transport(sc))


def test_parts_conserved_and_wip_breakdown():
    sc = line(rules=[TransportRule(start="CUT", end="SEW", batch=6, movers={"H": 1})],
              movers=[MoverPool(id="H", speed=60, home_x=12, home_y=3)])
    res = simulate(sc)
    rp = Replay(res)
    for t in (30, 100, 200):
        w = rp.wip_breakdown(t)
        assert w["to_move"] >= 0 and w["other"] >= 0
        assert w["processing"] + w["queued"] + w["to_move"] + w["other"] == w["total"]
    df = res.log.to_frame()
    picked, dropped = (df.event == "pickup").sum(), (df.event == "drop").sum()
    assert 0 <= picked - dropped <= 6  # at most one trip still on the way at the horizon
    assert (df.event == "pile_in").sum() == picked + rp.to_move(res.horizon)


def test_rule_specificity():
    sc = line(rules=[TransportRule(start="*", end="*", batch=3),
                     TransportRule(start="CUT", end="SEW", batch=5),
                     TransportRule(start="CUT-1", end="SEW", batch=7)])
    assert sc.transport_rule("CUT-1", "SEW").batch == 7
    assert sc.transport_rule("SOURCE", "CUT").batch == 3
    assert sc.transport_rule("SEW-1", "SINK").batch == 3


@pytest.mark.parametrize("rule, movers, msg", [
    (TransportRule(start="XX"), [], "start must be"),
    (TransportRule(end="SOURCE"), [], "end must be"),
    (TransportRule(batch=0), [], "batch >= 1"),
    (TransportRule(movers={"FL": 1}), [], "unknown mover"),
    (TransportRule(movers={"SELF": 0}), [], "must be > 0"),
    (TransportRule(), [MoverPool(id="SELF")], "reserved"),
    (TransportRule(), [MoverPool(id="H", speed=0)], "speed > 0"),
])
def test_transport_validation(rule, movers, msg):
    with pytest.raises(ValueError, match=msg):
        line(rules=[rule], movers=movers)


def test_soft_warnings():
    sc = line(rules=[TransportRule(start="SOURCE", end="*", movers={"OPERATOR": 1}),
                     TransportRule(start="SEW", end="CUT")],
              movers=[MoverPool(id="H")])
    w = validate_transport(sc)
    assert any("SOURCE have no operator" in x for x in w)
    assert any("matches no leg" in x for x in w)
    assert any("H is in no transport rule" in x for x in w)


def test_demo_and_excel_roundtrip(tmp_path):
    sc = Scenario.load("scenarios/transport_line.json")
    k = kpis(simulate(sc))
    assert k["throughput"] > 100 and k["transport"]["movers"]["FL-1"]["trips"] > 10
    p = tmp_path / "t.xlsx"
    export_excel(sc, p)
    x = pd.read_excel(p, sheet_name=None)
    assert len(x["Transport"]) == len(sc.transport) and len(x["Movers"]) == 2
    assert x["Transport"].loc[1, "movers"] == "OPERATOR:60; H:40"
    sc2 = import_excel(p, base=Scenario())
    assert sc2.model_dump(exclude={"name", "buffers"}) == sc.model_dump(exclude={"name", "buffers"})


def test_transport_with_assembly_kits():
    """Components carried by a forklift into an assembly kit lane."""
    sc = Scenario.load("scenarios/assembly_line.json")
    sc.movers = [MoverPool(id="FL", kind="forklift", speed=100, home_x=20, home_y=2)]
    sc.transport = [TransportRule(start="*", end="PACK", batch=6, max_wait=20, movers={"FL": 1})]
    k = kpis(simulate(sc))
    assert k["assembly"]["PACK6"]["kits"] > 25
    assert k["transport"]["movers"]["FL-1"]["trips"] > 20
