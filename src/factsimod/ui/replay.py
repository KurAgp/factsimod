"""Turn an event log into per-entity tracks the viewer can sample at any time t.

The viewer never runs simulation logic: it only asks `position(entity, t)` and
`machine_state(machine, t)`. Scrubbing backwards is therefore free.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field

import pandas as pd

from factsimod.engine.core import SimResult


@dataclass
class Track:
    # sorted segments (t0, t1, x0, y0, x1, y1)
    segs: list[tuple] = field(default_factory=list)
    t_start: float = 0.0
    t_end: float = float("inf")
    vis: list[tuple[float, float]] | None = None  # only visible inside these intervals (operators on a trip)
    hide: list[tuple[float, float]] = field(default_factory=list)  # hidden inside these (a driver on a vehicle)

    _starts: list[float] | None = None

    def pos(self, t: float):
        if t < self.t_start or t > self.t_end or not self.segs:
            return None
        if self.vis is not None and not any(a <= t <= b for a, b in self.vis):
            return None
        if self.hide and any(a <= t < b for a, b in self.hide):
            return None
        if self._starts is None or len(self._starts) != len(self.segs):
            self._starts = [s[0] for s in self.segs]
        i = bisect.bisect_right(self._starts, t) - 1
        if i < 0:
            s = self.segs[0]
            return (s[2], s[3])
        t0, t1, x0, y0, x1, y1 = self.segs[i]
        if t >= t1 or t1 == t0:
            return (x1, y1)
        f = (t - t0) / (t1 - t0)
        return (x0 + f * (x1 - x0), y0 + f * (y1 - y0))

    def heading(self, t: float) -> float | None:
        """Direction of travel (radians, 0 = +x) of the last leg that started at or before t."""
        if not self.segs:
            return None
        if self._starts is None or len(self._starts) != len(self.segs):
            self._starts = [s[0] for s in self.segs]
        i = bisect.bisect_right(self._starts, t) - 1
        while i >= 0:
            _, _, x0, y0, x1, y1 = self.segs[i]
            if abs(x1 - x0) + abs(y1 - y0) > 1e-6:
                return math.atan2(y1 - y0, x1 - x0)
            i -= 1
        return None


class Replay:
    def __init__(self, res: SimResult) -> None:
        self.res = res
        df = res.log.to_frame()
        self.horizon = res.horizon
        self.tracks: dict[str, Track] = {}
        self.kind: dict[str, str] = {}
        self.product: dict[str, str] = {}
        self.role: dict[str, str] = {}  # movers: handler / forklift / pallet_truck / operator
        self.driving: dict[str, list[tuple[float, float, str]]] = {}  # driver -> [(t0, t1, vehicle)]
        for r in df.itertuples():
            if r.etype == "mover" and r.event == "move":
                tr = self.tracks.setdefault(r.entity, Track(t_start=r.t))
                self.kind[r.entity] = "mover"
                self.role[r.entity] = r.attrs.get("role", "handler")
                tr.t_start = min(tr.t_start, r.t)
                tr.segs.extend(_path_segs(r))
                continue
            if r.etype in ("part", "worker"):
                tr = self.tracks.setdefault(r.entity, Track(t_start=r.t))
                self.kind[r.entity] = r.etype
                if r.event == "arrive":
                    tr.t_start = r.t
                    tr.segs.append((r.t, r.t, r.x0, r.y0, r.x0, r.y0))
                    self.product[r.entity] = r.attrs.get("product")
                elif r.event == "move":
                    tr.segs.extend(_path_segs(r))
                elif r.event in ("exit", "consume"):
                    tr.t_end = r.t
                elif r.event == "drive":  # a driver rides on the vehicle (drawn as the vehicle), gets off at x1, y1
                    tr.hide.append((r.t, r.t + r.dur))
                    tr.segs.append((r.t + r.dur, r.t + r.dur, r.x1, r.y1, r.x1, r.y1))
                    self.driving.setdefault(r.entity, []).append((r.t, r.t + r.dur, r.attrs.get("mover")))
        for wp in res.scenario.workers:  # idle workers stay visible at home
            for k in range(wp.count):
                wid = f"{wp.id}-{k + 1}"
                tr = self.tracks.setdefault(wid, Track())
                self.kind[wid] = "worker"
                tr.t_start = 0.0
                tr.segs.insert(0, (0.0, 0.0, wp.home_x, wp.home_y, wp.home_x, wp.home_y))
        for r in df[(df.etype == "machine") & (df.event == "away")].itertuples():
            tr = self.tracks.get(f"{r.entity}-OP")  # operators are visible only while away from the machine
            if tr is not None:
                tr.vis = (tr.vis or []) + [(r.t, r.t + r.dur)]
                tr.t_start = min(tr.t_start, r.t)
                tr.segs.append((r.t, r.t, tr.segs[0][2], tr.segs[0][3], tr.segs[0][2], tr.segs[0][3]))
        for mp in res.scenario.movers:  # idle handlers / forklifts wait at home
            for k in range(mp.count):
                mid = f"{mp.id}-{k + 1}"
                tr = self.tracks.setdefault(mid, Track())
                self.kind[mid], self.role[mid] = "mover", mp.kind
                tr.t_start = 0.0
                tr.segs.insert(0, (0.0, 0.0, mp.home_x, mp.home_y, mp.home_x, mp.home_y))
        for tr in self.tracks.values():
            tr.segs.sort(key=lambda s: s[0])
        self.generators = {m.id for m in res.scenario.machines if m.generator}
        self._build_off(df)
        self._build_machine_tracks(df)
        self._build_wip(df)
        self._build_outputs(df)
        self._build_amounts(df)

    def _build_machine_tracks(self, df) -> None:
        """Busy / down intervals (merged, sorted) and queue length step functions."""
        self.busy = self._merge(df, "start")
        self.down = self._merge(df, "down")
        self.blocked = self._merge(df, "blocked")
        stv = df[(df.etype == "machine") & (df.event == "starved")]
        sup = pd.Series([a.get("reason") == "supply" for a in stv["attrs"]], index=stv.index, dtype=bool)
        df_sup, stv = stv[sup], stv[~sup]
        self.starved = self._merge(stv, "starved")  # idle with parts in the area, none ready
        self._starved_t = {k: [a for a, _ in v] for k, v in self.starved.items()}
        self.no_supply = self._merge(df_sup, "starved")  # waiting for a consumable delivery
        self._no_supply_t = {k: [a for a, _ in v] for k, v in self.no_supply.items()}
        self.changeover = self._merge(df, "changeover")  # generator campaign switch
        self._changeover_t = {k: [a for a, _ in v] for k, v in self.changeover.items()}
        self.away = self._merge(df, "away")
        self._away_t = {k: [a for a, _ in v] for k, v in self.away.items()}
        self._blocked_t = {k: [a for a, _ in v] for k, v in self.blocked.items()}
        self._busy_t = {k: [a for a, _ in v] for k, v in self.busy.items()}
        self._down_t = {k: [a for a, _ in v] for k, v in self.down.items()}
        steps: dict[str, list[tuple[float, int]]] = {}
        p = df[(df.etype == "part") & df.event.isin(["queue", "start", "kit_in", "consume"])]
        made = {pr.id for pr in self.res.scenario.products if pr.assembled}
        gens = self.generators
        for r in p.itertuples():  # kit lanes count as the assembly machine's queue
            if r.event == "start" and (r.loc in gens or (r.attrs.get("op") == 0 and r.attrs.get("product") in made)):
                continue  # an assembled / generated part is born in the machine: it never queued
            steps.setdefault(r.loc, []).append((r.t, 1 if r.event in ("queue", "kit_in") else -1))
        self._q_t: dict[str, list[float]] = {}
        self._q_n: dict[str, list[int]] = {}
        for loc, lst in steps.items():
            n = 0
            self._q_t[loc], self._q_n[loc] = [], []
            for t, d in sorted(lst, key=lambda x: x[0]):
                n += d
                self._q_t[loc].append(t)
                self._q_n[loc].append(n)
        # parts still in their min dwell (area_in -> ready) are not yet waiting for the machine:
        # the area's fill bar shows them, the machine's tower does not
        dwell = {a.id for a in self.res.scenario.layout.wip_areas if a.min_dwell > 0}
        a = df[(df.etype == "part") & df.event.isin(["area_in", "ready"]) & df["loc"].isin(dwell)]
        dwelling: dict[str, list[tuple[float, int]]] = {}
        for r in a.itertuples():
            dwelling.setdefault(r.attrs.get("machine", ""), []).append((r.t, 1 if r.event == "area_in" else -1))
        self._dwell = {mid: _steps(lst) for mid, lst in dwelling.items()}

    @staticmethod
    def _merge(df, event: str) -> dict[str, list[tuple[float, float]]]:
        out: dict[str, list[tuple[float, float]]] = {}
        rows = df[(df.etype == "machine") & (df.event == event)]
        for r in rows.itertuples():
            out.setdefault(r.entity, []).append((r.t, r.t + r.dur))
        for k, v in out.items():
            v.sort()
            merged = [v[0]]
            for a, b in v[1:]:
                if a <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], b))
                else:
                    merged.append((a, b))
            out[k] = merged
        return out

    @staticmethod
    def _inside(ivs, starts, t: float) -> bool:
        i = bisect.bisect_right(starts, t) - 1
        return i >= 0 and ivs[i][0] <= t < ivs[i][1]

    def _build_wip(self, df) -> None:
        """Step functions: parts in system, parts in process, parts per WIP area."""
        p = df[df.etype == "part"]
        self.wip_t, self.wip_n = _steps([(r.t, 1 if r.event == "arrive" else -1)
                                         for r in p[p.event.isin(["arrive", "exit", "consume"])].itertuples()])
        # kit lanes: (machine, component) -> step function of parts waiting there
        self.kit_t: dict[tuple[str, str], list[float]] = {}
        self.kit_n: dict[tuple[str, str], list[int]] = {}
        k = p[p.event.isin(["kit_in", "consume"])]
        if len(k):
            comp = k["attrs"].apply(lambda a: a.get("product"))
            for (loc, c), g in k.groupby([k["loc"], comp]):
                self.kit_t[(loc, c)], self.kit_n[(loc, c)] = _steps(
                    [(r.t, 1 if r.event == "kit_in" else -1) for r in g.itertuples()])
        self.proc_t, self.proc_n = _steps([(r.t, 1 if r.event == "start" else -1)
                                           for r in p[p.event.isin(["start", "finish"])].itertuples()])
        self.pile_t, self.pile_n = _steps([(r.t, 1 if r.event == "pile_in" else -1)
                                           for r in p[p.event.isin(["pile_in", "pickup"])].itertuples()])
        self.area_t: dict[str, list[float]] = {}
        self.area_n: dict[str, list[int]] = {}
        a = p[p.event.isin(["area_in", "area_out"])]
        for loc, g in a.groupby("loc"):
            self.area_t[loc], self.area_n[loc] = _steps(
                [(r.t, 1 if r.event == "area_in" else -1) for r in g.itertuples()])
        # parked pallets: part -> [(t_in, t_out, level)] so stacked pallets are drawn on their level
        self.parked: dict[str, list[tuple[float, float, int]]] = {}
        t_in: dict[str, tuple[float, int]] = {}
        for r in a.itertuples():
            if r.event == "area_in":
                t_in[r.entity] = (r.t, int((r.attrs or {}).get("level", 1)))
            elif r.entity in t_in:
                t0, lv = t_in.pop(r.entity)
                self.parked.setdefault(r.entity, []).append((t0, r.t, lv))
        for ent, (t0, lv) in t_in.items():
            self.parked.setdefault(ent, []).append((t0, math.inf, lv))
        self._build_dwell(p, df)

    def _build_dwell(self, p, df) -> None:
        """Ready state of parts in min-dwell areas, ready counts per area and lane keys."""
        dwell = {a.id for a in self.res.scenario.layout.wip_areas if a.min_dwell > 0}
        # part -> [(t_in, t_ready, t_out)] while parked in a min-dwell area
        self.waits: dict[str, list[tuple[float, float, float]]] = {}
        open_: dict[str, list] = {}
        ready_steps: dict[str, list] = {}
        for r in p[p.event.isin(["area_in", "ready", "area_out"]) & p["loc"].isin(dwell)].itertuples():
            if r.event == "area_in":
                open_[r.entity] = [r.t, math.inf]
            elif r.event == "ready" and r.entity in open_:
                open_[r.entity][1] = r.t
                ready_steps.setdefault(r.loc, []).append((r.t, 1))
            elif r.event == "area_out" and r.entity in open_:
                t0, tr = open_.pop(r.entity)
                self.waits.setdefault(r.entity, []).append((t0, tr, r.t))
                if tr < math.inf:
                    ready_steps.setdefault(r.loc, []).append((r.t, -1))
        for ent, (t0, tr) in open_.items():
            self.waits.setdefault(ent, []).append((t0, tr, math.inf))
        self.ready_t: dict[str, list[float]] = {}
        self.ready_n: dict[str, list[int]] = {}
        for loc, st in ready_steps.items():
            self.ready_t[loc], self.ready_n[loc] = _steps(st)
        # (area, lane) -> [(t, key or None, closed?)]
        self.lane_log: dict[tuple[str, int], list[tuple[float, str | None, bool]]] = {}
        for r in df[df.etype == "area"].itertuples():
            ln, key = r.attrs["lane"], r.attrs.get("key")
            if r.event == "lane_open":
                st = (r.t, key, False)
            elif r.attrs.get("why") == "empty":
                st = (r.t, None, False)
            else:
                st = (r.t, key, True)
            self.lane_log.setdefault((r.loc, ln), []).append(st)
        self._lane_ts = {k: [x[0] for x in v] for k, v in self.lane_log.items()}

    def _build_off(self, df) -> None:
        """Calendar time away: entity -> [(off, on, reason)]."""
        self.off: dict[str, list[tuple[float, float, str]]] = {}
        open_: dict[str, tuple[float, str]] = {}
        for r in df[df.event.isin(["off", "on"])].itertuples():
            if r.event == "off":
                open_[r.entity] = (r.t, (r.attrs or {}).get("reason", ""))
            elif r.entity in open_:
                t0, why = open_.pop(r.entity)
                self.off.setdefault(r.entity, []).append((t0, r.t, why))
        for ent, (t0, why) in open_.items():
            self.off.setdefault(ent, []).append((t0, math.inf, why))
        self._off_t = {k: [a for a, _, _ in v] for k, v in self.off.items()}

    def off_reason(self, entity: str, t: float) -> str | None:
        """'break' / 'shift' while the worker / vehicle / machine is away by its calendar, else None."""
        ts = self._off_t.get(entity)
        if not ts:
            return None
        i = bisect.bisect_right(ts, t) - 1
        if i >= 0:
            a, b, why = self.off[entity][i]
            if a <= t < b:
                return why
        return None

    def _build_amounts(self, df) -> None:
        """Running totals of the amounts (kg, m ...) that left at the sink and were scrapped."""
        self.amount_t: dict[str, tuple[list[float], dict[str, list[float]]]] = {}
        for key, rows, fld in (("out", df[(df.etype == "part") & (df.event == "exit")], "part_attrs"),
                               ("scrap", df[(df.etype == "machine") & (df.event == "scrap")], "amounts")):
            if rows.empty:
                continue
            rows = rows[[fld in a for a in rows["attrs"]]].sort_values("t", kind="stable")
            if rows.empty:
                continue
            ts, acc, tot = [], {}, {}
            for r in rows.itertuples():
                for k, v in r.attrs[fld].items():
                    tot[k] = tot.get(k, 0.0) + v
                ts.append(r.t)
                for k, v in tot.items():
                    acc.setdefault(k, [0.0] * (len(ts) - 1)).append(v)
            self.amount_t[key] = (ts, acc)

    def amounts(self, t: float, key: str = "out") -> dict[str, float]:
        """Amounts finished (`out`) or scrapped (`scrap`) up to time t."""
        if key not in self.amount_t:
            return {}
        ts, acc = self.amount_t[key]
        i = bisect.bisect_right(ts, t) - 1
        return {k: v[i] for k, v in acc.items()} if i >= 0 else {k: 0.0 for k in acc}

    def _build_outputs(self, df) -> None:
        """Generator output places: when each generated part fills / stands full on its place,
        and which product each generator fills over time."""
        self.outs: dict[str, tuple[float, float, float]] = {}  # part -> (fill start, full at, leaves place)
        self.out_t: dict[str, list[float]] = {}
        self.out_n: dict[str, list[int]] = {}
        self.gen_log: dict[str, list[tuple[float, str]]] = {}  # generator -> [(fill start, product)]
        if not self.generators:
            return
        p = df[(df.etype == "part") & df["loc"].isin(self.generators)]
        fill: dict[str, list[float]] = {}
        gen_of: dict[str, str] = {}
        for r in p[p.event.isin(["start", "finish"])].itertuples():
            fill.setdefault(r.entity, []).append(r.t)
            gen_of[r.entity] = r.loc
        moves = df[(df.etype == "part") & (df.event == "move") & df.entity.isin(fill.keys())].groupby("entity").t.first()
        steps: dict[str, list] = {}
        for ent, ts in fill.items():
            t_full = ts[1] if len(ts) > 1 else math.inf
            self.outs[ent] = (ts[0], t_full, float(moves.get(ent, math.inf)))
            steps.setdefault(gen_of[ent], []).extend([(ts[0], 1)] + ([(self.outs[ent][2], -1)]
                                                                     if self.outs[ent][2] < math.inf else []))
        self.out_t, self.out_n = {}, {}
        for g, st in steps.items():
            self.out_t[g], self.out_n[g] = _steps(st)
        m = df[(df.etype == "machine") & (df.event == "start") & df.entity.isin(self.generators)]
        for r in m.itertuples():
            self.gen_log.setdefault(r.entity, []).append((r.t, r.attrs.get("product")))
        self._gen_ts = {k: [a for a, _ in v] for k, v in self.gen_log.items()}

    def output_state(self, entity: str, t: float) -> str | None:
        """'filling' / 'full' while a generated part stands on its output place at t, else None."""
        o = self.outs.get(entity)
        if o is None or not (o[0] <= t < o[2]):
            return None
        return "filling" if t < o[1] else "full"

    def output_count(self, mid: str, t: float) -> int:
        """Pallets on generator `mid`'s output places at t (the one filling included)."""
        return self._at(self.out_t.get(mid, []), self.out_n.get(mid, []), t) if self.gen_log else 0

    def gen_product(self, mid: str, t: float) -> str | None:
        """Product generator `mid` fills (or last filled) at t."""
        ts = self._gen_ts.get(mid, []) if self.gen_log else []
        i = bisect.bisect_right(ts, t) - 1
        return self.gen_log[mid][i][1] if i >= 0 else None

    @staticmethod
    def _at(ts: list[float], ns: list[int], t: float) -> int:
        i = bisect.bisect_right(ts, t) - 1
        return ns[i] if i >= 0 else 0

    def wip(self, t: float) -> int:
        """Parts in the system at time t."""
        return self._at(self.wip_t, self.wip_n, t)

    def in_process(self, t: float) -> int:
        return self._at(self.proc_t, self.proc_n, t)

    def parked_level(self, entity: str, t: float) -> int | None:
        """Level (1 = floor) of the WIP-area place the part occupies at t, None when not parked."""
        for t0, t1, lv in self.parked.get(entity, ()):
            if t0 <= t < t1:
                return lv
        return None

    def part_ready(self, entity: str, t: float) -> bool | None:
        """In a min-dwell area at t: has the part aged enough to leave? None = not in such an area."""
        for t0, tr, t1 in self.waits.get(entity, ()):
            if t0 <= t < t1:
                return bool(t >= tr)
        return None

    def ready_count(self, area_id: str, t: float) -> int:
        """Parts in min-dwell area `area_id` that may leave (ready) at t."""
        return self._at(self.ready_t.get(area_id, []), self.ready_n.get(area_id, []), t)

    def lane_state(self, area_id: str, lane: int, t: float) -> tuple[str | None, bool]:
        """(key held by the lane or None when free, closed to new parts?) at t."""
        ts = self._lane_ts.get((area_id, lane), [])
        i = bisect.bisect_right(ts, t) - 1
        if i < 0:
            return None, False
        _, key, closed = self.lane_log[(area_id, lane)][i]
        return key, closed

    def idle_reason(self, mid: str, t: float) -> str | None:
        """'not_ready' while the machine waits for a part in its area to become ready, 'supply' while it waits
        for a consumable delivery, else None."""
        if self._inside(self.no_supply.get(mid, []), self._no_supply_t.get(mid, []), t):
            return "supply"
        return "not_ready" if self._inside(self.starved.get(mid, []), self._starved_t.get(mid, []), t) else None

    def area_count(self, area_id: str, t: float) -> int:
        return self._at(self.area_t.get(area_id, []), self.area_n.get(area_id, []), t)

    @property
    def kit_machines(self) -> set[str]:
        return {loc for loc, _ in self.kit_t}

    def to_move(self, t: float) -> int:
        """Parts on transfer piles waiting for their batch or a mover."""
        return self._at(self.pile_t, self.pile_n, t)

    def kit_status(self, t: float) -> dict[str, dict[str, int]]:
        """{assembly machine: {component: parts waiting}} at time t."""
        out: dict[str, dict[str, int]] = {}
        for (loc, c), ts in self.kit_t.items():
            out.setdefault(loc, {})[c] = self._at(ts, self.kit_n[(loc, c)], t)
        return out

    def wip_breakdown(self, t: float) -> dict[str, int]:
        """total / processing / queued (waiting for a machine or kit, incl. WIP areas) /
        to_move (on transfer piles) / other (moving, blocked)."""
        total, proc = self.wip(t), self.in_process(t)
        queued = sum(self.queue_len(m, t) for m in self._q_t)
        pile = self.to_move(t)
        return {"total": total, "processing": proc, "queued": queued, "to_move": pile,
                "other": max(0, total - proc - queued - pile)}

    def position(self, entity: str, t: float):
        return self.tracks[entity].pos(t)

    def heading(self, entity: str, t: float) -> float | None:
        return self.tracks[entity].heading(t)

    def machine_state(self, mid: str, t: float) -> str:
        """'down' > 'off' (calendar) > 'away' (operator carrying) > 'changeover' > 'blocked' > 'busy' > 'idle'."""
        if self._inside(self.down.get(mid, []), self._down_t.get(mid, []), t):
            return "down"
        if self.off_reason(mid, t):
            return "off"
        if self._inside(self.away.get(mid, []), self._away_t.get(mid, []), t):
            return "away"
        if self._inside(self.changeover.get(mid, []), self._changeover_t.get(mid, []), t):
            return "changeover"
        if self._inside(self.blocked.get(mid, []), self._blocked_t.get(mid, []), t):
            return "blocked"
        if self._inside(self.busy.get(mid, []), self._busy_t.get(mid, []), t):
            return "busy"
        return "idle"

    def queue_len(self, mid: str, t: float) -> int:
        i = bisect.bisect_right(self._q_t.get(mid, []), t) - 1
        return self._q_n[mid][i] if i >= 0 else 0

    def tower_len(self, mid: str, t: float) -> int:
        """Parts waiting to be processed: the machine's queue minus those still in their min dwell."""
        return max(0, self.queue_len(mid, t) - self.dwelling(mid, t))

    def dwelling(self, mid: str, t: float) -> int:
        """Parts for the machine still in their min dwell in a WIP area (0 without dwell)."""
        ts, ns = self._dwell.get(mid, ([], []))
        i = bisect.bisect_right(ts, t) - 1
        return ns[i] if i >= 0 else 0


def _steps(deltas: list[tuple[float, int]]) -> tuple[list[float], list[int]]:
    ts, ns, n = [], [], 0
    for t, d in sorted(deltas, key=lambda x: x[0]):
        n += d
        if ts and ts[-1] == t:
            ns[-1] = n
        else:
            ts.append(t)
            ns.append(n)
    return ts, ns


def _path_segs(r) -> list[tuple]:
    """Split a move into one segment per polyline leg, timed by leg length."""
    pts = (r.attrs or {}).get("path") or [(r.x0, r.y0), (r.x1, r.y1)]
    if len(pts) < 2:
        pts = [(r.x0, r.y0), (r.x1, r.y1)]
    lens = [math.dist(pts[k], pts[k + 1]) for k in range(len(pts) - 1)]
    total = sum(lens)
    if total <= 0 or r.dur <= 0:
        return [(r.t, r.t + r.dur, pts[0][0], pts[0][1], pts[-1][0], pts[-1][1])]
    out, t = [], r.t
    for k, L in enumerate(lens):
        t1 = t + r.dur * L / total
        out.append((t, t1, pts[k][0], pts[k][1], pts[k + 1][0], pts[k + 1][1]))
        t = t1
    return out
