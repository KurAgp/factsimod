from factsimod.layout.paths import PathService
from factsimod.scenario.models import Scenario


def test_moving_machine_changes_distance():
    sc = Scenario.load("scenarios/toy_line.json")
    ps = PathService(sc)
    src = (sc.arrivals[0].source_x, sc.arrivals[0].source_y)
    d1 = ps.distance(src, ps.access_point("CUT-1"))
    sc.machines[0].x += 10
    d2 = PathService(sc).distance(src, PathService(sc).access_point("CUT-1"))
    assert d2 > d1


def test_wall_forces_detour():
    sc = Scenario.load("scenarios/toy_line.json")
    ps = PathService(sc)
    a, b = (18.0, 2.0), (22.0, 2.0)  # either side of the wall at x=19.5..20.5, y<8
    assert ps.distance(a, b) > 4.0 + 6.0


def test_validate_layout_flags_problems():
    from factsimod.layout.validate import validate_layout

    sc = Scenario.load("scenarios/toy_line.json")
    assert validate_layout(sc) == []
    sc.machines[1].x, sc.machines[1].y = sc.machines[0].x, sc.machines[0].y
    sc.machines[2].x = -5
    w = validate_layout(sc)
    assert any("overlaps" in x for x in w) and any("sticks out" in x for x in w)
