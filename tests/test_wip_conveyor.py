"""WIP areas, conveyors and obstacle-free animation paths."""
import math

import pytest

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.layout.paths import PathService
from factsimod.layout.validate import validate_layout
from factsimod.scenario.models import Conveyor, Dist, Scenario, WipArea
from factsimod.ui.replay import Replay

DEMO = "scenarios/wip_conveyor_line.json"


def _moves(res):
    df = res.log.to_frame()
    return df[(df.event == "move")]


@pytest.mark.parametrize("path", ["scenarios/toy_line.json", DEMO])
def test_animation_paths_never_cross_obstacles_or_machines(path):
    sc = Scenario.load(path)
    res = simulate(sc)
    ps = PathService(sc)
    for r in _moves(res).itertuples():
        if r.attrs.get("via"):
            continue  # belts are checked by layout validation
        pts = r.attrs["path"]
        # first / last legs connect an off-grid endpoint to its own cell; all inner legs must be clear
        for a, b in zip(pts[1:-1], pts[2:-1]):
            assert ps.clear_line(a, b), f"{r.entity} crosses an obstacle between {a} and {b}"


def test_no_diagonal_corner_cutting():
    sc = Scenario.load("scenarios/toy_line.json")
    ps = PathService(sc)
    for (i, j) in list(ps.g.nodes)[:4000]:
        if ps.g.has_edge((i, j), (i + 1, j + 1)):
            assert (i + 1, j) not in ps.blocked and (i, j + 1) not in ps.blocked
        if ps.g.has_edge((i + 1, j), (i, j + 1)):
            assert (i, j) not in ps.blocked and (i + 1, j + 1) not in ps.blocked


def test_replay_follows_path_around_wall():
    sc = Scenario.load("scenarios/toy_line.json")
    wall = sc.layout.obstacles[0]
    rp = Replay(simulate(sc))
    for ent, tr in rp.tracks.items():
        for t0, t1, x0, y0, x1, y1 in tr.segs:
            for f in (0.25, 0.5, 0.75):
                x, y = x0 + f * (x1 - x0), y0 + f * (y1 - y0)
                assert not (wall.x < x < wall.x + wall.w and wall.y < y < wall.y + wall.h), ent


def test_move_distance_equals_path_length():
    res = simulate(Scenario.load("scenarios/toy_line.json"))
    for r in _moves(res).head(200).itertuples():
        pts = r.attrs["path"]
        L = sum(math.dist(pts[k], pts[k + 1]) for k in range(len(pts) - 1))
        assert abs(L - r.attrs["dist"]) < 1e-2


def test_wip_area_capacity_respected_and_parts_park_on_slots():
    sc = Scenario.load(DEMO)
    area = sc.layout.wip_areas[1]  # WIP-SEW, capacity 6
    res = simulate(sc)
    rp = Replay(res)
    assert max(rp.area_n.get(area.id, [0])) <= area.size()
    df = res.log.to_frame()
    ins = df[(df.event == "area_in") & (df["loc"] == area.id)]
    assert len(ins) > 0
    slots = {(x, y) for x, y, _ in area.slots()}
    assert all((r.x0, r.y0) in slots for r in ins.itertuples())
    k = kpis(res)
    assert k["wip_areas"][area.id]["max"] <= area.size()
    assert k["wip_areas"][area.id]["visits"] == len(ins)


def test_full_wip_area_blocks_upstream():
    sc = Scenario.load("scenarios/toy_line.json")
    # tiny area in front of the only packing machine -> upstream machines get blocked
    sc.layout.wip_areas = [WipArea(id="TINY", x=30, y=8, w=1.4, h=0.7, capacity=1, machines=["PACK-1"])]
    for m in sc.machines:
        m.queue_capacity = None
    sc.machines[-1].default_time = Dist(kind="const", a=sc.machines[-1].default_time.mean() * 2)
    k = kpis(simulate(sc))
    assert k["wip_areas"]["TINY"]["max"] == 1
    assert k["wip_areas"]["TINY"]["full_share"] > 0.3
    assert sum(k["machine_blocked"].values()) > 0


def test_conveyor_carries_parts_at_belt_speed_and_capacity():
    sc = Scenario.load(DEMO)
    belt = sc.layout.conveyors[0]
    res = simulate(sc)
    df = res.log.to_frame()
    rides = df[(df.event == "move") & df["attrs"].apply(lambda a: a.get("via") == belt.id)]
    assert len(rides) > 0
    L = sum(math.dist(belt.points[k], belt.points[k + 1]) for k in range(len(belt.points) - 1))
    assert all(abs(r.dur - L / belt.speed) < 1e-6 for r in rides.itertuples())
    # never more than `capacity` parts on the belt at once
    ev = sorted([(r.t, 1) for r in rides.itertuples()] + [(r.t + r.dur, -1) for r in rides.itertuples()],
                key=lambda e: (e[0], e[1]))
    n = peak = 0
    for _, d in ev:
        n += d
        peak = max(peak, n)
    assert peak <= belt.capacity
    assert kpis(res)["conveyors"][belt.id]["parts"] == len(rides)


def test_conveyor_to_sink_and_auto_points():
    sc = Scenario.load("scenarios/toy_line.json")
    sc.layout.conveyors = [Conveyor(id="OUT", start="PACK-1", end="SINK", speed=10)]
    res = simulate(sc)
    k = kpis(res)
    df = res.log.to_frame()
    exits = (df.event == "exit").sum()
    assert k["conveyors"]["OUT"]["parts"] >= exits > 0  # every finished part rode the belt


def test_wip_series_and_kpis_consistent():
    sc = Scenario.load("scenarios/toy_line.json")
    res = simulate(sc)
    rp, k = Replay(res), kpis(res)
    assert rp.wip(sc.run.horizon) == k["wip_end"]
    assert 0 < k["wip_mean"] <= k["wip_max"]
    b = rp.wip_breakdown(200)
    assert b["total"] == b["processing"] + b["queued"] + b["other"]
    assert all(rp.wip(t) >= 0 for t in range(0, 480, 10))


def test_schema_rejects_bad_refs_and_old_files_load():
    sc = Scenario.load("scenarios/toy_line.json")
    assert sc.layout.wip_areas == [] and sc.layout.conveyors == []
    data = sc.model_dump()
    data["layout"]["wip_areas"] = [{"id": "A", "x": 1, "y": 1, "machines": ["NOPE"]}]
    with pytest.raises(ValueError, match="unknown machine NOPE"):
        Scenario.model_validate(data)
    data["layout"]["wip_areas"] = []
    data["layout"]["conveyors"] = [{"id": "B", "start": "CUT-1", "end": "MARS"}]
    with pytest.raises(ValueError, match="unknown station MARS"):
        Scenario.model_validate(data)


def test_validation_flags_belt_through_wall_and_area_overlap():
    sc = Scenario.load("scenarios/toy_line.json")
    sc.layout.conveyors = [Conveyor(id="X", start="CUT-2", end="SEW-2", points=[(15, 4), (25, 4)])]
    m = sc.machines[0]
    sc.layout.wip_areas = [WipArea(id="W", x=m.x - 1, y=m.y - 1, machines=[m.id])]
    w = validate_layout(sc)
    assert any("Conveyor X runs through" in x for x in w)
    assert any("WIP area W overlaps" in x for x in w)
