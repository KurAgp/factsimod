"""Minimum dwell and pick rules in WIP areas (ready, lanes, top first, not_ready waits)."""
import pandas as pd
import pytest

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import Model, simulate
from factsimod.layout.validate import is_error, validate_layout
from factsimod.scenario.excel_io import export_excel, import_excel
from factsimod.scenario.models import Scenario, WipArea
from factsimod.ui.replay import Replay

DWELL = 480.0  # minimum dwell [min] in the dwell tests


def _area(**kw) -> WipArea:
    # 14 places along x x 6 lanes in front of PACK-1 (toy line: parts come from SEW-1/2 and CUT-1/2)
    return WipArea(id="HOLD", x=27.5, y=3.0, w=10.0, h=4.2, machines=["PACK-1"], **kw)


def _line(area: WipArea, horizon: float = 3000.0, slow: float = 1.0, warmup: float | None = None) -> Scenario:
    sc = Scenario.load("scenarios/toy_line.json")
    sc.layout.wip_areas = [area]
    for m in sc.machines:
        m.queue_capacity = None
    for arr in sc.arrivals:
        arr.interarrival.a *= slow
    sc.run.horizon = horizon
    if warmup is not None:
        sc.run.warmup = warmup
    return sc


def _replay_area(res, area_id="HOLD"):
    """Walk the area's events in log order and check the physical invariants; yields per event."""
    df = res.log.to_frame()
    return df[df["loc"].eq(area_id) & df.event.isin(["area_in", "ready", "area_out", "lane_open", "lane_close"])]


def test_defaults_switch_the_rules_off():
    a = WipArea(id="A", x=0, y=0)
    assert not a.ruled and not a.uses_lanes
    assert (a.min_dwell, a.pick_rule, a.lane_key, a.lane_close_after) == (0.0, "fifo", "none", None)
    df = simulate(Scenario.load("scenarios/wip_conveyor_line.json")).log.to_frame()
    assert not set(df.event) & {"ready", "lane_open", "lane_close", "starved"}
    ain = df[df.event == "area_in"]
    assert len(ain) and all({"born_at", "origin"} <= set(a) for a in ain["attrs"])
    assert all("age" in a for a in df[df.event == "area_out"]["attrs"])


def test_min_dwell_no_part_leaves_early_random_times():
    sc = _line(_area(min_dwell=DWELL, levels=2), horizon=6 * 1440.0, slow=5.0)
    res = simulate(sc)
    ev = _replay_area(res)
    born, ready = {}, {}
    n_out = 0
    for r in ev.itertuples():
        if r.event == "area_in":
            born[r.entity] = r.attrs["born_at"]
            assert r.attrs["origin"] in {"SEW-1", "SEW-2", "CUT-1", "CUT-2"}
        elif r.event == "ready":
            ready[r.entity] = r.t
            assert r.t >= born[r.entity] + DWELL - 1e-9
        elif r.event == "area_out":
            n_out += 1
            assert r.t - born[r.entity] >= DWELL - 1e-9, f"{r.entity} left after {r.t - born[r.entity]:.1f} min"
            assert r.attrs["age"] == pytest.approx(r.t - born[r.entity])
            assert ready[r.entity] <= r.t
    assert n_out > 100
    k = kpis(res)["wip_areas"]["HOLD"]
    assert k["early_picks"] == 0 and k["age_mean"] >= DWELL and k["ready_wait_mean"] >= 0


def test_littles_law_mean_fill_is_rate_times_stay():
    sc = _line(_area(min_dwell=DWELL, levels=2), horizon=20 * 1440.0, slow=5.0, warmup=1440.0)
    k = kpis(simulate(sc))["wip_areas"]["HOLD"]
    assert k["mean"] > 30
    assert k["mean"] == pytest.approx(k["in_rate"] * k["stay_mean"], rel=0.02)


@pytest.mark.parametrize("rule", ["oldest_ready", "lane_fifo", "lane_block"])
def test_lane_key_origin_never_mixes_two_origins(rule):
    sc = _line(_area(min_dwell=30.0, pick_rule=rule, lane_key="origin", lane_close_after=20.0, levels=2))
    res = simulate(sc)
    present: dict[int, dict[str, int]] = {}
    origin = {}
    for r in _replay_area(res).itertuples():
        if r.event == "area_in":
            origin[r.entity] = r.attrs["origin"]
            assert r.attrs["key"] == r.attrs["origin"]
            lane = present.setdefault(r.attrs["lane"], {})
            lane[origin[r.entity]] = lane.get(origin[r.entity], 0) + 1
            assert len([o for o, n in lane.items() if n > 0]) == 1, f"lane {r.attrs['lane']} mixes {lane}"
        elif r.event == "area_out":
            present[r.attrs["lane"]][origin[r.entity]] -= 1
    k = kpis(res)["wip_areas"]["HOLD"]
    assert k["mixed_lanes"] == 0 and k["visits"] > 300
    if rule == "oldest_ready":  # without a lane key lanes do mix (KPI key = product then): the KPI can see it
        sc.layout.wip_areas[0] = _area(min_dwell=30.0, pick_rule=rule, levels=2)
        assert kpis(simulate(sc))["wip_areas"]["HOLD"]["mixed_lanes"] > 0


def test_physical_rules_top_first_lane_order_and_closed_lanes():
    for kw in ({"levels": 2}, {"min_dwell": 60.0, "pick_rule": "oldest_ready", "levels": 2},
               {"min_dwell": 60.0, "pick_rule": "lane_fifo", "lane_key": "product", "levels": 2},
               {"min_dwell": 60.0, "pick_rule": "lane_block", "lane_key": "product", "lane_close_after": 30.0, "levels": 2}):
        a = _area(**kw)
        res = simulate(_line(a))
        held: dict[tuple, str] = {}
        pending: dict[int, int] = {}  # closed lane -> parts still on their way to it
        cycle: dict[int, list] = {}  # lane -> places left in the current open..empty cycle
        closes = 0
        for r in _replay_area(res).itertuples():
            at = r.attrs
            if r.event == "lane_close":
                if at["why"] in ("full", "timeout"):
                    closes += 1
                    pending[at["lane"]] = at["parts"] - sum(1 for p in held if p[0] == at["lane"])
                else:
                    assert not any(p[0] == at["lane"] for p in held)
                    pending.pop(at["lane"], None)
                    cycle.pop(at["lane"], None)
                continue
            if r.event not in ("area_in", "area_out"):
                continue
            place = (at["lane"], at["pos"], at["level"])
            if r.event == "area_in":
                assert place not in held
                if at["level"] > 1:
                    assert (at["lane"], at["pos"], at["level"] - 1) in held
                if at["lane"] in pending:  # only parts reserved before the lane closed may still come
                    pending[at["lane"]] -= 1
                    assert pending[at["lane"]] >= 0
                held[place] = r.entity
            else:
                assert held.pop(place) == r.entity
                assert (at["lane"], at["pos"], at["level"] + 1) not in held, "a bottom pallet left from under a top one"
                cycle.setdefault(at["lane"], []).append((at["pos"], at["level"]))
                seq = cycle[at["lane"]]
                if a.pick_rule == "lane_fifo":  # emptied from pos 1 on, top first on each place
                    assert seq == sorted(seq, key=lambda p: (p[0], -p[1]))
                if a.pick_rule == "lane_block":  # emptied last-in first-out from the open end
                    assert seq == sorted(seq, key=lambda p: (-p[0], -p[1]))
                    assert at["lane"] in pending or not any(p[0] == at["lane"] for p in held), "picked an open lane"
        if a.pick_rule == "lane_block":
            assert closes > 0


def test_fifo_strict_order_and_oldest_ready_takes_the_oldest_ready():
    res = simulate(_line(_area(min_dwell=45.0)))
    ev = _replay_area(res)
    ins = list(ev[ev.event == "area_in"].entity)
    outs = list(ev[ev.event == "area_out"].entity)
    assert outs == ins[:len(outs)]  # one machine, one level: strict FIFO

    res = simulate(_line(_area(min_dwell=45.0, pick_rule="oldest_ready", levels=2)))
    parked: dict[str, dict] = {}
    for r in _replay_area(res).itertuples():
        if r.event == "area_in":
            parked[r.entity] = {"born": r.attrs["born_at"], "place": (r.attrs["lane"], r.attrs["pos"]),
                                "level": r.attrs["level"], "ready": False}
        elif r.event == "ready":
            parked[r.entity]["ready"] = True
        elif r.event == "area_out":  # the part taken is the oldest of the ready top pallets
            tops = [p for p in parked.values() if p["ready"] and not any(
                q["place"] == p["place"] and q["level"] > p["level"] for q in parked.values())]
            me = parked.pop(r.entity)
            assert me in tops
            assert all(me["born"] <= p["born"] + 1e-9 for p in tops)


def test_not_ready_wait_is_logged_and_replayed():
    sc = _line(_area(min_dwell=240.0, pick_rule="lane_fifo", lane_key="origin", levels=2), horizon=1500.0, slow=2.0)
    res = simulate(sc)
    df = res.log.to_frame()
    st = df[df.event == "starved"]
    assert len(st) and set(st.entity) == {"PACK-1"}
    assert all(a["reason"] == "not_ready" and a["area"] == "HOLD" for a in st["attrs"])
    k = kpis(res)
    assert 0 < k["machine_not_ready"]["PACK-1"] < 1
    assert k["wip_areas"]["HOLD"]["lane_fill_mean"] > 0
    rp = Replay(res)
    s0 = st.iloc[0]
    assert rp.idle_reason("PACK-1", s0.t + s0.dur / 2) == "not_ready"
    assert rp.machine_state("PACK-1", s0.t + s0.dur / 2) == "idle"
    r0 = df[df.event == "ready"].iloc[0]
    assert rp.part_ready(r0.entity, r0.t - 1) is False and rp.part_ready(r0.entity, r0.t + 0.01) is True
    assert rp.ready_count("HOLD", r0.t + 0.01) >= 1
    lo = df[df.event == "lane_open"].iloc[0]
    assert rp.lane_state("HOLD", lo["attrs"]["lane"], lo.t + 0.01)[0] == lo["attrs"]["key"]


def test_lane_block_closes_by_timeout_and_same_seed_same_log():
    sc = _line(_area(pick_rule="lane_block", lane_key="origin+product", lane_close_after=15.0))
    a = simulate(sc).log.to_frame()
    b = simulate(sc).log.to_frame()
    assert a.to_csv() == b.to_csv()
    why = [x["why"] for x in a[a.event == "lane_close"]["attrs"]]
    assert "timeout" in why and "empty" in why
    keys = {x["key"] for x in a[a.event == "lane_open"]["attrs"]}
    assert keys <= {f"{o}+{p}" for o in ("SEW-1", "SEW-2", "CUT-1", "CUT-2") for p in ("A", "B")}
    k = kpis(simulate(sc))["wip_areas"]["HOLD"]
    assert 0 < k["locked_share"] < 1


def test_validation_excel_and_assembly_guard(tmp_path):
    sc = _line(_area(min_dwell=DWELL, pick_rule="lane_block", lane_key="origin", levels=2))
    w = validate_layout(sc)
    assert any("HOLD: lane block without 'close lane after'" in x for x in w)
    p = tmp_path / "dwell.xlsx"
    export_excel(sc, p)
    assert {"min_dwell", "pick_rule", "lane_key", "lane_close_after"} <= set(pd.read_excel(p, "WipAreas").columns)
    assert import_excel(p, base=sc).layout.wip_areas == sc.layout.wip_areas
    asm = Scenario.load("scenarios/assembly_line.json")
    made = next(p for p in asm.products if p.assembled)
    mid = next(m.id for m in asm.machines if m.type == made.routing[0].machine_type)
    asm.layout.wip_areas = [WipArea(id="K", x=1, y=1, machines=[mid], min_dwell=10.0)]
    assert any(is_error(x) and "assembly machine" in x for x in validate_layout(asm))
    with pytest.raises(ValueError, match="assembly machine"):
        Model(asm)


def test_tower_counts_parts_ready_for_the_machine():
    # no dwell: every waiting part counts (area or not)
    sc = Scenario.load("scenarios/wip_conveyor_line.json")
    rp = Replay(simulate(sc, seed=1))
    ts = range(0, int(sc.run.horizon), 10)
    assert all(rp.tower_len(m.id, t) == rp.queue_len(m.id, t) for m in sc.machines for t in ts)
    assert all(rp.dwelling(m.id, t) == 0 for m in sc.machines for t in ts)
    # dwell: parts still dwelling (area_in .. ready) are left out of the tower, ready ones count
    sc = _line(_area(min_dwell=DWELL, levels=2), horizon=4 * 1440.0, slow=5.0)
    res = simulate(sc, seed=1)
    rp, ev = Replay(res), _replay_area(res)
    t_in = dict(zip(ev[ev.event == "area_in"].entity, ev[ev.event == "area_in"].t))
    t_rd = dict(zip(ev[ev.event == "ready"].entity, ev[ev.event == "ready"].t))
    for t in range(0, int(sc.run.horizon), 30):
        dwelling = sum(a <= t < t_rd.get(p, float("inf")) for p, a in t_in.items())
        assert rp.dwelling("PACK-1", t) == dwelling
        assert rp.tower_len("PACK-1", t) == max(0, rp.queue_len("PACK-1", t) - dwelling)
    assert max(rp.queue_len("PACK-1", t) for t in range(0, int(DWELL) - 40, 10)) > 0  # parts dwell at first ...
    assert all(rp.tower_len("PACK-1", t) == 0 for t in range(0, int(DWELL) - 40, 10))  # ... but none is ready yet
