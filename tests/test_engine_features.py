import random

from factsimod.analytics.kpi import kpis, replicate
from factsimod.engine.core import simulate
from factsimod.scenario.models import Dist, Scenario
from factsimod.ui.replay import Replay


def test_triangular_respects_bounds_and_mean():
    d, rng = Dist(kind="tri", a=3, b=4, c=6), random.Random(1)
    s = [d.sample(rng) for _ in range(20000)]
    assert 3 <= min(s) and max(s) <= 6
    assert abs(sum(s) / len(s) - d.mean()) < 0.05


def test_breakdowns_create_downtime_and_replay_state():
    sc = Scenario.load("scenarios/toy_line.json")  # CUT-1 has breakdowns
    res = simulate(sc)
    k = kpis(res)
    assert 0 < k["machine_downtime"]["CUT-1"] < 0.5
    assert k["machine_downtime"]["CUT-2"] == 0
    rp = Replay(res)
    a, b = rp.down["CUT-1"][0]
    assert rp.machine_state("CUT-1", (a + b) / 2) == "down"


def test_breakdowns_increase_waiting():
    from factsimod.analytics.kpi import waiting_times

    sc = Scenario.load("scenarios/mm1_benchmark.json")
    sc.run.horizon = 20000
    base = waiting_times(simulate(sc)).mean()
    sc.machines[0].mtbf, sc.machines[0].mttr = Dist(kind="exp", a=60), Dist(kind="exp", a=10)
    assert waiting_times(simulate(sc)).mean() > base


def test_queue_len_never_negative_and_replications():
    sc = Scenario.load("scenarios/toy_line.json")
    rp = Replay(simulate(sc))
    assert all(rp.queue_len(m.id, t) >= 0 for m in sc.machines for t in range(0, 480, 20))
    assert replicate(sc, 3)["throughput"][0] > 0


def _tandem(buffer_slots):
    """Fast S1 (1 min) feeding slow S2 (3 min); arrivals every 1.5 min."""
    d = {
        "name": "tandem", "layout": {"width": 20, "height": 10},
        "machine_types": [{"id": "A"}, {"id": "B"}],
        "machines": [
            {"id": "S1", "type": "A", "x": 5, "y": 5, "default_time": {"kind": "const", "a": 1}},
            {"id": "S2", "type": "B", "x": 12, "y": 5, "default_time": {"kind": "const", "a": 3},
             "queue_capacity": buffer_slots},
        ],
        "products": [{"id": "X", "routing": [{"machine_type": "A"}, {"machine_type": "B"}]}],
        "arrivals": [{"product": "X", "interarrival": {"kind": "const", "a": 1.5}, "source_x": 1, "source_y": 5}],
        "run": {"horizon": 300, "sink_x": 19, "sink_y": 5},
    }
    return Scenario.model_validate(d)


def test_finite_buffer_blocks_upstream_and_respects_capacity():
    res = simulate(_tandem(1))
    k = kpis(res)
    assert k["machine_blocked"]["S1"] > 0.2          # S1 waits for S2's buffer
    assert k["machine_blocked"]["S2"] == 0
    rp = Replay(res)
    assert max(rp.queue_len("S2", t) for t in range(0, 300)) <= 1
    a, b = rp.blocked["S1"][0]
    assert rp.machine_state("S1", (a + b) / 2) == "blocked"


def test_unlimited_buffer_never_blocks():
    k = kpis(simulate(_tandem(None)))
    assert k["machine_blocked"]["S1"] == 0

