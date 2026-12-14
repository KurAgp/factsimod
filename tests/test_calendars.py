"""Shift and break calendars for workers, vehicles and machines."""
import pytest

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.layout.validate import validate_layout
from factsimod.scenario.excel_io import export_excel, import_excel
from factsimod.scenario.models import (
    Arrival,
    Calendar,
    Dist,
    Machine,
    MachineType,
    MoverPool,
    Operation,
    Product,
    RunSettings,
    Scenario,
    TransportRule,
    WorkerPool,
    breaks_from_text,
    shifts_from_text,
    shifts_to_text,
)

DAY = 1440.0
BREAKS = Calendar(id="B", shifts=[(0, 480)], breaks=[(120, 15), (240, 30), (360, 15)])


def _cell(wcal=None, mcal=None, iat=2.0, horizon=480.0, workers=1, cal=BREAKS) -> Scenario:
    """One machine whose operation needs a worker; arrivals faster than the machine (bottleneck)."""
    return Scenario(
        machine_types=[MachineType(id="M")],
        machines=[Machine(id="M1", type="M", x=10, y=10, default_time=Dist(kind="const", a=5), calendar=mcal)],
        products=[Product(id="P", routing=[Operation(machine_type="M", skill="op")])],
        workers=[WorkerPool(id="W", skill="op", count=workers, home_x=10, home_y=8, calendar=wcal)],
        arrivals=[Arrival(product="P", interarrival=Dist(kind="const", a=iat), source_x=2, source_y=10)],
        calendars=[cal], run=RunSettings(horizon=horizon, sink_x=20, sink_y=10))


def _off(df, entity):
    ev = df[(df.entity == entity) & df.event.isin(["off", "on"])].sort_values("t")
    out, t0 = [], None
    for r in ev.itertuples():
        if r.event == "off":
            t0 = r.t
        else:
            out.append((t0, r.t))
    return out


def test_calendar_intervals_night_shift_weekend_and_stagger():
    c = Calendar(id="3x8", shifts=shifts_from_text("06:00-14:00; 14:00-22:00; 22:00-06:00"),
                 breaks=breaks_from_text("10:00/15; 02:00/30"))
    assert c.shifts == [(360, 840), (840, 1320), (1320, 1800)] and shifts_to_text(c.shifts).endswith("22:00-06:00")
    assert c.off_intervals(DAY) == [(120, 150, "break"), (600, 615, "break")]  # 02:00 belongs to the night shift
    week = Calendar(id="5d", shifts=[(360, 840)], breaks=[(720, 30)], days=5, stagger=True)
    off = week.off_intervals(7 * DAY, k=1)
    assert (750, 780, "break") in off  # second member: one break length later
    assert any(a <= 5 * DAY + 400 < b and why == "shift" for a, b, why in off)  # Saturday off
    assert week.available(7 * DAY) == 5 * (480 - 30)
    with pytest.raises(ValueError, match="start < end"):
        Calendar(id="x", shifts=[(600, 500)])
    with pytest.raises(ValueError, match="days must be 1..7"):
        Calendar(id="x", days=0)


def test_no_calendar_no_events_and_unknown_calendar_is_an_error():
    df = simulate(Scenario.load("scenarios/transport_line.json")).log.to_frame()
    assert df[df.event.isin(["off", "on"])].empty
    bad = _cell().model_dump()
    bad["workers"][0]["calendar"] = "nope"
    with pytest.raises(ValueError, match="unknown calendar nope"):
        Scenario.model_validate(bad)


@pytest.mark.parametrize("who", ["worker", "machine"])
def test_no_task_starts_while_off_and_output_drops_in_proportion(who):
    base = kpis(simulate(_cell()))["throughput"]
    sc = _cell(wcal="B") if who == "worker" else _cell(mcal="B")
    res = simulate(sc)
    df = res.log.to_frame()
    ent = "W-1" if who == "worker" else "M1"
    off = _off(df, ent)
    assert len(off) == 3
    starts = df[(df.entity == "M1") & (df.event == "start")]
    for a, b in off:  # a task that had started is finished first, but none starts while off
        assert not ((starts.t >= a - 1e-9) & (starts.t < b - 1e-9)).any()
    late = df[(df.entity == ent) & (df.event == "off")]["attrs"].apply(lambda x: x["late"])
    assert (late >= 0).all() and (late > 0).any()  # it went off after finishing the job in hand
    share = BREAKS.available(480) / 480  # 420 / 480
    assert kpis(res)["throughput"] == pytest.approx(base * share, rel=0.03)


def test_staggered_breaks_keep_someone_working():
    cal = Calendar(id="S", shifts=[(0, 480)], breaks=[(120, 30)], stagger=True)
    df = simulate(_cell(wcal="S", workers=2, cal=cal, iat=1.5)).log.to_frame()
    a, b = _off(df, "W-1"), _off(df, "W-2")
    assert len(a) == len(b) == 1 and a[0][1] <= b[0][0] + 1e-9  # one after the other, never both away
    k = kpis(simulate(_cell(wcal="S", workers=2, cal=cal, iat=1.5)))
    for w in ("W-1", "W-2"):
        v = k["transport"]["people"][w]
        assert v["available_share"] == pytest.approx(450 / 480, abs=0.01) and v["busy_of_available"] <= 1 + 1e-9


def _gen_line(driver_cal=True, tasks=True) -> Scenario:
    """A generator (no calendar) whose pallets a forklift with a driver takes to the sink; drivers on breaks."""
    cal = Calendar(id="D", shifts=[(0, 1440)], breaks=[(200, 60), (600, 60)])
    return Scenario(
        machine_types=[MachineType(id="GEN", w=3, h=2)],
        machines=[Machine(id="G1", type="GEN", x=6, y=10, generator=True, output_slots=None,
                          default_time=Dist(kind="const", a=10))],
        products=[Product(id="A", routing=[Operation(machine_type="GEN")])],
        workers=[WorkerPool(id="DRV", skill="forklift", count=1, home_x=20, home_y=3,
                            calendar="D" if driver_cal else None)] if tasks else [],
        movers=[MoverPool(id="FL", kind="forklift", count=1, speed=60, capacity=1, home_x=20, home_y=3,
                          driver_skill="forklift" if tasks else None, calendar=None if tasks else "D")],
        transport=[TransportRule(start="GEN", end="SINK", movers={"FL": 1.0})],
        calendars=[cal], run=RunSettings(horizon=900, sink_x=30, sink_y=10))


@pytest.mark.parametrize("tasks", [True, False])
def test_generator_keeps_producing_while_movers_are_on_break(tasks):
    res = simulate(_gen_line(tasks=tasks))
    df = res.log.to_frame()
    ent = "DRV-1" if tasks else "FL-1"
    off = _off(df, ent)
    assert len(off) == 2
    fills = df[(df.entity == "G1") & (df.event == "start")]
    picks = df[(df.event == "pickup")]
    for a, b in off:
        assert ((fills.t > a) & (fills.t < b)).sum() >= 5  # the generator does not stop
        assert not ((picks.t > a + 1e-9) & (picks.t < b - 1e-9)).any()  # nobody carries meanwhile
    k = kpis(res)
    assert k["machine_utilisation"]["G1"] > 0.99
    brk = k["breaks"]["D"]
    assert brk["windows"] == 2 and brk["to_move_end_mean"] > brk["to_move_start_mean"]  # pallets pile up
    assert brk["to_move_recovery_mean"] is not None and brk["to_move_recovery_mean"] > 0


def test_kpis_availability_replay_and_excel(tmp_path):
    res = simulate(_cell(mcal="B"))
    k = kpis(res)
    assert k["machine_available"]["M1"] == pytest.approx(BREAKS.available(480) / 480, abs=0.02)
    assert k["machine_utilisation_available"]["M1"] == pytest.approx(
        k["machine_utilisation"]["M1"] / k["machine_available"]["M1"])
    from factsimod.ui.replay import Replay
    rp = Replay(res)
    a, b = _off(res.log.to_frame(), "M1")[1]
    assert rp.machine_state("M1", (a + b) / 2) == "off" and rp.off_reason("M1", (a + b) / 2) == "break"
    assert rp.machine_state("M1", b + 0.5) != "off"
    sc = _cell(wcal="B")
    sc.calendars.append(Calendar(id="N", shifts=[(1320, 1800)], breaks=[(120, 30)], days=5, stagger=True))
    sc.machines[0].calendar = "N"
    p = tmp_path / "c.xlsx"
    export_excel(sc, p)
    back = import_excel(p, base=Scenario())
    assert back.calendars == sc.calendars and back.workers[0].calendar == "B" and back.machines[0].calendar == "N"
    sc.calendars.append(Calendar(id="X", shifts=[(360, 840)], breaks=[(1000, 10)]))
    w = validate_layout(sc)
    assert any("Calendar X is used by no" in x for x in w) and any("never inside a shift" in x for x in w)
