from factsimod.engine.core import simulate
from factsimod.scenario.models import Scenario
from factsimod.ui.replay import Replay


def test_replay_positions_inside_floor():
    sc = Scenario.load("scenarios/toy_line.json")
    rp = Replay(simulate(sc))
    for t in (0, 50, 200, 470):
        for e in rp.tracks:
            p = rp.position(e, t)
            if p:
                assert 0 <= p[0] <= sc.layout.width and 0 <= p[1] <= sc.layout.height
