"""Vehicles + drivers, pallet trucks, task priority / dispatch, orthogonal paths."""
import pandas as pd
import pytest

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.layout.paths import PathService, polyline_length
from factsimod.layout.validate import validate_layout
from factsimod.scenario.excel_io import export_excel, import_excel
from factsimod.scenario.models import (
    Arrival,
    Dist,
    Machine,
    MachineType,
    MoverPool,
    Operation,
    Product,
    RunSettings,
    Scenario,
    TransportRule,
    WipArea,
    WorkerPool,
)


def _line(n_fl=1, n_drv=1, driver=True, iat=1.0, horizon=3000.0, seed=1, prio=0, dispatch="fifo",
          pallet_trucks=0, mode="share", split=False) -> Scenario:
    """Source -> A1/A2 -> (vehicles) -> B1 -> (vehicles) -> sink; with iat 1 the vehicles are the bottleneck."""
    movers = [MoverPool(id="FL", kind="forklift", count=n_fl, speed=60, speed_empty=80, capacity=1, handling=1.0,
                        home_x=20, home_y=2, driver_skill="forklift" if driver else None)]
    movs = {"FL": 1.0}
    if pallet_trucks:
        movers.append(MoverPool(id="PT", kind="pallet_truck", count=pallet_trucks, speed=50, capacity=1,
                                handling=0.5, can_stack=False, home_x=20, home_y=22,
                                driver_skill="pallet_truck" if driver else None))
        movs["PT"] = 1.0
    return Scenario(
        machine_types=[MachineType(id="A", w=2, h=1.5), MachineType(id="B", w=2, h=1.5)],
        machines=[Machine(id="A1", type="A", x=5, y=5, default_time=Dist(kind="exp", a=4)),
                  Machine(id="A2", type="A", x=5, y=18, default_time=Dist(kind="exp", a=4)),
                  Machine(id="B1", type="B", x=35, y=12, default_time=Dist(kind="exp", a=2.5))],
        products=[Product(id="P", routing=[Operation(machine_type="A"), Operation(machine_type="B")])],
        arrivals=[Arrival(product="P", interarrival=Dist(kind="exp", a=iat), source_x=1, source_y=12)],
        workers=[WorkerPool(id="DRV", skill="forklift", skills=["pallet_truck"], count=n_drv, home_x=20, home_y=2)]
        if driver else [],
        movers=movers,
        transport=[TransportRule(start="A", end="B", movers={"FL": 1.0} if split else movs, mode=mode),
                   TransportRule(start="B", end="SINK", movers={"PT": 1.0} if split else movs, priority=prio,
                                 mode=mode)],
        run=RunSettings(horizon=horizon, sink_x=39, sink_y=12, seed=seed, dispatch=dispatch))


def _ev(df, event, **kw):
    out = df[df.event == event]
    for k, v in kw.items():
        out = out[out[k] == v]
    return out


def test_defaults_keep_the_old_store_dispatch():
    mp = MoverPool(id="X")
    assert (mp.speed_empty, mp.handling, mp.stack_time, mp.can_stack, mp.driver_skill) == (None, 0.0, 0.0, True, None)
    assert mp.empty_speed == mp.speed
    r = TransportRule()
    assert (r.priority, r.mode, r.tasked) == (0, "share", False)
    run = RunSettings()
    assert run.diagonal_moves and run.dispatch == "fifo"
    for f in ("transport_line", "wip_conveyor_line", "toy_line"):
        assert not Scenario.load(f"scenarios/{f}.json").uses_tasks
    df = simulate(Scenario.load("scenarios/transport_line.json")).log.to_frame()
    assert df[df.event.isin(["task_wait", "no_driver", "drive"])].empty


def test_one_driver_one_forklift_equals_a_forklift_without_driver():
    """The task queue path (with a driver) gives exactly the old result when the driver never has to walk."""
    a = kpis(simulate(_line(1, 1, driver=True)))
    b = kpis(simulate(_line(1, 0, driver=False)))
    assert a["throughput"] == b["throughput"]
    assert a["transport"]["movers"]["FL-1"]["trips"] == b["transport"]["movers"]["FL-1"]["trips"]


@pytest.mark.parametrize("n_fl", [2, 3])
def test_one_driver_more_forklifts_same_capacity(n_fl):
    one = sum(kpis(simulate(_line(1, 1, seed=s, horizon=2000)))["throughput"] for s in (1, 2))
    more = sum(kpis(simulate(_line(n_fl, 1, seed=s, horizon=2000)))["throughput"] for s in (1, 2))
    assert abs(more - one) <= 0.02 * one
    two = sum(kpis(simulate(_line(2, 2, seed=s, horizon=2000)))["throughput"] for s in (1, 2))
    assert two > 1.25 * one  # a second driver does add capacity


def test_driver_changes_vehicle_and_never_drives_two_at_once():
    res = simulate(_line(1, 1, pallet_trucks=1, split=True, iat=4.0, horizon=1500))  # A>B forklift, B>sink truck
    df = res.log.to_frame()
    drive = _ev(df, "drive", entity="DRV-1").sort_values("t")
    assert set(drive["attrs"].apply(lambda a: a["mover"])) == {"FL-1", "PT-1"}
    assert ((drive.t + drive.dur).iloc[:-1].values <= drive.t.iloc[1:].values + 1e-9).all()
    walks = df[(df.etype == "worker") & (df.event == "move")]
    assert len(walks) and (walks["attrs"].apply(lambda a: a.get("role")) == "driver").all()
    mv = df[(df.etype == "mover") & (df.event == "move")]
    assert (mv["attrs"].apply(lambda a: a.get("driver")) == "DRV-1").all()  # every vehicle move has its driver
    k = kpis(res)
    assert k["transport"]["people"]["DRV-1"]["trips"] == len(drive)
    assert k["transport"]["movers"]["PT-1"]["driver_wait_share"] > 0  # stood free while the driver was on FL-1


def test_high_priority_task_is_served_before_lower_ones():
    res = simulate(_line(1, 1, prio=5, horizon=2000))
    tw = _ev(res.log.to_frame(), "task_wait")
    pr = tw["attrs"].apply(lambda a: a["priority"])
    hi = tw[pr == 5]
    lo = tw[pr == 0]
    assert len(hi) and len(lo)
    t_assign = lo.t + lo.dur
    for ta in t_assign:  # no low task got a vehicle while a high one was waiting
        assert not ((hi.t < ta - 1e-9) & (hi.t + hi.dur > ta + 1e-9)).any()
    k = kpis(res)["transport"]["tasks"]
    assert list(k) == [5, 0] and k[5]["wait_mean"] < k[0]["wait_mean"]
    assert k[5]["wait_p95"] >= k[5]["wait_mean"] * 0.5 and k[0]["tasks"] == len(lo)


@pytest.mark.parametrize("dispatch,served", [("fifo", "far"), ("nearest", "near")])
def test_dispatch_fifo_takes_the_oldest_nearest_the_closest(dispatch, served):
    from factsimod.engine.core import Model, Task
    sc = _line(1, 0, driver=False, dispatch=dispatch, prio=1)  # prio makes the queue active
    m = Model(sc)
    far = Task(0, 0.0, 1, (39.0, 24.0), ["FL"], "far", m.env.event())  # older, far from the forklift (20, 2)
    near = Task(0, 1.0, 2, (21.0, 3.0), ["FL"], "near", m.env.event())
    m.tasks = [far, near]
    m._assign()
    assert {"far": far, "near": near}[served].ev.triggered and len(m.tasks) == 1
    hi = Task(3, 2.0, 3, (39.0, 24.0), ["FL"], "hi", m.env.event())
    lo = Task(0, 0.5, 4, (21.0, 3.0), ["FL"], "lo", m.env.event())
    m.tasks = [hi, lo]
    m.free_units["FL"] = [m.mover_stores["FL"].items[0]]
    m._assign()
    assert hi.ev.triggered and not lo.ev.triggered  # priority first, whatever the dispatch


def test_first_free_uses_every_listed_pool_and_vehicle_settings():
    res = simulate(_line(1, 0, driver=False, pallet_trucks=1, mode="first_free", horizon=1500))
    df = res.log.to_frame()
    mv = df[(df.etype == "mover") & (df.event == "move")]
    assert set(mv.entity) == {"FL-1", "PT-1"}
    loaded = mv["attrs"].apply(lambda a: a.get("load", 0) > 0)
    hand = mv[loaded]["attrs"].apply(lambda a: a["handling"])
    assert set(hand[mv[loaded].entity == "FL-1"]) == {1.0} and set(hand[mv[loaded].entity == "PT-1"]) == {0.5}
    fl_empty = mv[(~loaded) & (mv.entity == "FL-1")]
    assert (fl_empty.dur - fl_empty["attrs"].apply(lambda a: a["dist"]) / 80).abs().max() < 1e-9  # speed_empty
    fl_full = mv[loaded & (mv.entity == "FL-1")]
    assert (fl_full.dur - fl_full["attrs"].apply(lambda a: a["dist"]) / 60).abs().max() < 1e-9
    sc = _line(1, 0, driver=False, horizon=500)
    sc.transport[0].handling = 2.5  # a rule's own handling replaces the vehicle's on that leg
    mv = simulate(sc).log.to_frame()
    legs = mv[(mv.etype == "mover") & mv["attrs"].apply(lambda a: a.get("load", 0) > 0)]["attrs"]
    assert {a["handling"] for a in legs if a["leg"].startswith("A")} == {2.5}
    assert {a["handling"] for a in legs if a["leg"].startswith("B")} == {1.0}


def _stack_line(kind: str) -> Scenario:
    sc = _line(1, 0, driver=False, iat=3.0, horizon=1500)
    sc.machines[2].default_time = Dist(kind="const", a=5)  # B1 slower: its area fills up
    sc.movers[0] = MoverPool(id="V", kind=kind, count=1, speed=60, capacity=1, handling=1.0, stack_time=0.5,
                             can_stack=kind != "pallet_truck", home_x=20, home_y=2)
    for r in sc.transport:
        r.movers = {"V": 1.0}
    sc.layout.wip_areas = [WipArea(id="BUF", x=26, y=14.5, w=4, h=2, slot_w=1.0, slot_h=1.0, levels=2,
                                   machines=["B1"])]
    return sc


def test_pallet_truck_never_stacks_forklift_stacks_with_stack_time():
    pt = simulate(_stack_line("pallet_truck")).log.to_frame()
    lv = _ev(pt, "area_in", loc="BUF")["attrs"].apply(lambda a: a["level"])
    assert len(lv) and set(lv) == {1}
    fl = simulate(_stack_line("forklift")).log.to_frame()
    ins = _ev(fl, "area_in", loc="BUF")
    assert 2 in set(ins["attrs"].apply(lambda a: a["level"]))
    # a pallet the forklift lifts onto level 2: unloading = handling / 2 + stack_time after the loaded move
    mv = fl[(fl.etype == "mover") & (fl.event == "move") & fl["attrs"].apply(lambda a: a.get("load", 0) > 0)]
    drops = _ev(fl, "drop", loc="B1")
    up = ins[ins["attrs"].apply(lambda a: a["level"] == 2)]
    for pid in up.entity[:5]:
        t_drop = drops[drops.entity == pid].t.iloc[0]
        arr = (mv.t + mv.dur)[(mv.t + mv.dur) <= t_drop + 1e-9].max()
        assert t_drop - arr == pytest.approx(0.5 + 0.5)
    assert any("cannot stack" in w for w in validate_layout(_stack_line("pallet_truck")))


def test_orthogonal_paths_are_axis_parallel_and_manhattan():
    sc = Scenario.load("scenarios/transport_line.json")
    diag = PathService(sc)
    sc.run.diagonal_moves = False
    ps = PathService(sc)
    a, b = (1.0, 1.0), (30.0, 20.0)
    pth = ps.path(a, b)
    assert all(abs(p[0] - q[0]) < 1e-9 or abs(p[1] - q[1]) < 1e-9 for p, q in zip(pth, pth[1:]))  # noqa: RUF007
    assert polyline_length(pth) >= abs(a[0] - b[0]) + abs(a[1] - b[1]) - 1e-6
    assert ps.distance(a, b) > diag.distance(a, b)
    df = simulate(sc).log.to_frame()
    for path in df[df.event == "move"]["attrs"].apply(lambda a: a["path"]):
        assert all(abs(p[0] - q[0]) < 1e-6 or abs(p[1] - q[1]) < 1e-6 for p, q in zip(path, path[1:]))  # noqa: RUF007


def test_same_seed_same_log_and_validation(tmp_path):
    sc = _line(2, 1, pallet_trucks=1, mode="first_free", prio=2, dispatch="nearest", horizon=800)
    pd.testing.assert_frame_equal(simulate(sc).log.to_frame(), simulate(sc).log.to_frame())
    p = tmp_path / "v.xlsx"
    export_excel(sc, p)
    back = import_excel(p, base=Scenario())
    assert back.model_dump(exclude={"name", "layout"}) == sc.model_dump(exclude={"name", "layout"})
    bad = sc.model_dump()
    bad["movers"][0]["driver_skill"] = "crane"
    with pytest.raises(ValueError, match="no worker pool has the driver skill crane"):
        Scenario.model_validate(bad)
    bad = sc.model_dump()
    bad["transport"][0]["movers"] = {"FL": 1.0, "SELF": 1.0}
    with pytest.raises(ValueError, match="first_free picks among mover pools only"):
        Scenario.model_validate(bad)


def test_replay_hides_a_driver_on_his_vehicle():
    from factsimod.ui.replay import Replay
    res = simulate(_line(1, 1, pallet_trucks=1, split=True, iat=4.0, horizon=600))
    rp = Replay(res)
    dr = _ev(res.log.to_frame(), "drive", entity="DRV-1").sort_values("t")
    gap = dr.t.shift(-1) - (dr.t + dr.dur) > 0.01
    d = dr[gap].iloc[0]  # a drive after which the driver stands free for a while
    assert rp.position("DRV-1", d.t + d.dur / 2) is None
    assert rp.position("DRV-1", d.t + d.dur + 1e-6) == pytest.approx((d.x1, d.y1))
    assert rp.role["PT-1"] == "pallet_truck"
