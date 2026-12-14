"""Walls really block: a wall that closes a route stops the run with an error that points at it,
a wall with a gap is walked around, and nothing (parts, workers, movers) passes through a wall."""
import math

import pytest

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.layout.paths import PathService
from factsimod.layout.validate import Issue, RouteError, is_error, validate_layout
from factsimod.scenario.models import Rect, Scenario, WorkerPool


def through_walls(sc: Scenario, res) -> list:
    """Moves whose drawn path enters a wall (sampled every 10 cm)."""
    df = res.log.to_frame()
    mv = df[df.event == "move"]
    bad = []
    for r, a in zip(mv.itertuples(), mv["attrs"]):
        pts = a.get("path") or [(r.x0, r.y0), (r.x1, r.y1)]
        for p, q in zip(pts, pts[1:]):
            n = max(1, int(math.dist(p, q) / 0.1))
            for k in range(n + 1):
                x, y = p[0] + (q[0] - p[0]) * k / n, p[1] + (q[1] - p[1]) * k / n
                if any(o.x < x < o.x + o.w and o.y < y < o.y + o.h for o in sc.layout.obstacles):
                    bad.append((r.entity, r.etype, p, q))
                    break
    return bad


def box(sc: Scenario, x0: float, y0: float, x1: float, y1: float, t: float = 0.5) -> None:
    """Four walls closing the rectangle (x0, y0)-(x1, y1)."""
    sc.layout.obstacles += [Rect(x=x0, y=y0, w=x1 - x0, h=t), Rect(x=x0, y=y1 - t, w=x1 - x0, h=t),
                            Rect(x=x0, y=y0, w=t, h=y1 - y0), Rect(x=x1 - t, y=y0, w=t, h=y1 - y0)]


def test_wall_across_the_floor_stops_the_run():
    sc = Scenario.load("scenarios/transport_line.json")
    sc.layout.obstacles[0].h = sc.layout.height  # wall 1 now cuts the floor in two
    w = validate_layout(sc)
    errs = [x for x in w if is_error(x)]
    assert errs and is_error(w[0])  # errors come first
    assert errs[0].ref == ("obstacle", 0) and errs[0].startswith("Wall 1 blocks the way")
    assert not any("stays idle" in x for x in w)  # consequences are not listed on top of the cause
    with pytest.raises(RouteError, match="Wall 1"):
        simulate(sc)
    assert not is_error(Issue("plain")) and Issue("x", level="error").level == "error"


def test_wall_with_a_gap_is_walked_around():
    sc = Scenario.load("scenarios/transport_line.json")
    o = sc.layout.obstacles[0]
    o.h = sc.layout.height - 3  # 3 m gap at the top
    assert not [x for x in validate_layout(sc) if is_error(x)]
    res = simulate(sc)
    assert kpis(res)["throughput"] > 50
    assert through_walls(sc, res) == []
    # the long wall now stands right of SEW-1: its pile of finished parts moves aside
    ps = PathService(sc)
    pile = ps.pile_point("SEW-1", ps.access_point("SEW-1"))
    assert ps.is_free(*pile) and not (o.x <= pile[0] <= o.x + o.w)


def test_walled_off_machine_stays_idle_and_the_line_still_runs():
    sc = Scenario.load("scenarios/toy_line.json")
    box(sc, 21.5, 7.0, 26.5, 12.5)  # closes SEW-2 in (with its access side)
    w = validate_layout(sc)
    assert not [x for x in w if is_error(x)]
    idle = next(x for x in w if "SEW-2" in x and "stays idle" in x)
    assert idle.ref == ("machine", "SEW-2")
    res = simulate(sc)
    df = res.log.to_frame()
    assert not ((df.entity == "SEW-2") & (df.event == "start")).any()
    assert kpis(res)["throughput"] > 50
    assert through_walls(sc, res) == []


def test_workers_never_walk_through_walls():
    sc = Scenario.load("scenarios/toy_line.json")
    box(sc, 2.0, 1.0, 6.0, 4.5)
    sc.workers.append(WorkerPool(id="SHUT", skill="sew", count=2, home_x=4.0, home_y=2.75))
    assert not [x for x in validate_layout(sc) if is_error(x)]  # SEWOP can still reach the sewing machines
    res = simulate(sc)
    df = res.log.to_frame()
    assert not (df.entity.str.startswith("SHUT-") & (df.event == "move")).any()
    assert through_walls(sc, res) == []
    # without the free pool nobody can sew: an error that names the wall around the home
    sc.workers = [w for w in sc.workers if w.id != "SEWOP"]
    errs = [x for x in validate_layout(sc) if is_error(x)]
    assert errs and "sew workers can't walk" in errs[0] and errs[0].ref[0] == "obstacle"
    with pytest.raises(RouteError):
        simulate(sc)


def test_mover_shut_in_is_an_error():
    sc = Scenario.load("scenarios/transport_line.json")
    fl = next(m for m in sc.movers if m.id == "FL")
    box(sc, fl.home_x - 1.5, fl.home_y - 1.5, fl.home_x + 1.5, fl.home_y + 1.5)
    errs = [x for x in validate_layout(sc) if is_error(x)]
    assert any("mover FL can't get from its home" in x for x in errs)


def test_regions_and_blockers():
    sc = Scenario.load("scenarios/toy_line.json")
    sc.layout.obstacles[0].h = sc.layout.height
    ps = PathService(sc)
    left, right = (5.0, 20.0), (30.0, 5.0)
    assert not ps.reachable(left, right) and ps.reachable(left, (2.0, 2.0))
    assert ps.blockers(left, right)[0] == ("obstacle", 0)
    assert ps.blockers(left, (2.0, 2.0)) == []
