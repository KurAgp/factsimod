"""Layout sanity checks shown to the user before/after a run. Returns human-readable warnings.

Most findings are warnings (the run still makes sense). Errors (`Issue.level == "error"`) mean
the run would be wrong - e.g. a wall cuts parts off from the next machine - and stop it."""
from __future__ import annotations

from pydantic import ValidationError

from factsimod.layout.geometry import machine_rect
from factsimod.layout.paths import PathService
from factsimod.scenario.models import MOVER_OPERATOR, MOVER_SELF, Scenario


class Issue(str):
    """A warning text that also says which object it is about, so the UI can jump to it.

    `ref` = (kind, key): ("machine", id), ("area", id), ("obstacle", index), ("conveyor", id),
    ("source", arrival index), ("sink", ""), ("product", id), ("rule", index), ("mover", id).
    `level` = "warning" or "error" (errors stop a run).
    It is still a plain string for everything else (printing, `in`, comparisons)."""

    ref: tuple[str, str | int] | None
    level: str

    def __new__(cls, text: str, kind: str | None = None, key: str | int = "", level: str = "warning") -> "Issue":
        obj = super().__new__(cls, text)
        obj.ref = (kind, key) if kind else None
        obj.level = level
        return obj


def is_error(w: str) -> bool:
    return getattr(w, "level", "warning") == "error"


class RouteError(ValueError):
    """Raised by the engine when a wall or machine cuts off a route the run needs."""


def _overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


# ------------------------------------------------------------------ schema errors in plain words
FIELD_NAMES = {
    "interarrival": "Time between arrivals", "default_time": "Processing time", "setup_time": "Setup time",
    "process_time": "Per-product time", "mtbf": "Time between failures", "mttr": "Repair time",
    "pm_every": "Maintenance every", "pm_time": "Maintenance takes", "quantity": "Quantity", "start": "Release",
    "due": "Due", "order": "Order id", "goto": "Rework", "scrap_rate": "Scrap %", "horizon": "Horizon",
    "warmup": "Warm-up", "capacity": "Capacity", "queue_capacity": "Input buffer", "count": "Count",
    "speed": "Speed", "speed_empty": "Empty speed", "batch": "Batch", "max_wait": "Max wait", "time": "Time",
    "shifts": "Shifts", "breaks": "Breaks", "days": "Working days", "cost": "Cost per part",
    "cost_hour": "Cost / h", "output_qty": "Output per kit", "kit_buffer": "Kit buffer",
}
_LISTS = {  # scenario list -> (label, selection kind, key field or None = index)
    "machines": ("Machine", "machine", "id"), "machine_types": ("Machine type", "type", "id"),
    "products": ("Product", "product", "id"), "arrivals": ("Arrival stream", "source", None),
    "workers": ("Worker pool", "worker", "id"), "movers": ("Mover pool", "mover", "id"),
    "transport": ("Transport rule", "rule", None), "calendars": ("Calendar", "calendar", "id"),
    "supplies": ("Supply", "supply", None), "wip_areas": ("WIP area", "area", "id"),
    "conveyors": ("Conveyor", "conveyor", "id"),
}


def describe_error(sc: Scenario, loc: tuple, msg: str) -> Issue:
    """One pydantic error as a sentence with the object it is about ('Arrival stream 1 (A) › Time between
    arrivals: uniform: high (1.0) < low (5.0)') and a ref the UI can jump to."""
    msg = msg.removeprefix("Value error, ")
    where, ref, obj = [], None, sc
    loc = list(loc)
    while loc:
        seg = loc.pop(0)
        if isinstance(seg, str) and seg in _LISTS and loc and isinstance(loc[0], int):
            i = loc.pop(0)
            label, kind, key = _LISTS[seg]
            items = getattr(obj, seg, None) or []
            item = items[i] if i < len(items) else None
            if key and item is not None:
                name = f"{label} {getattr(item, key)}"
                ref = ref or (kind, getattr(item, key))
            else:
                extra = f" ({item.product})" if seg == "arrivals" and item is not None else ""
                name = f"{label} {i + 1}{extra}"
                ref = ref or (kind, i)
            where.append(name)
            obj = item
        elif seg == "routing" and loc and isinstance(loc[0], int):
            where.append(f"step {loc.pop(0) + 1}")
        elif seg == "run":
            where.append("Run settings")
        elif seg in ("layout",) or isinstance(seg, int):
            continue
        elif isinstance(seg, str) and seg in FIELD_NAMES:
            where.append(FIELD_NAMES[seg])
            if seg == "process_time" and loc and isinstance(loc[0], str):
                where[-1] += f" of {loc.pop(0)}"
            break
    if where and msg.startswith(where[0]):  # the message already names the object ("Machine M-1: ...")
        where = where[1:]
    text = (" › ".join(where) + ": " if where else "") + msg
    kind, key = ref if ref and ref[0] in ("machine", "product", "source", "rule", "mover", "calendar", "area",
                                          "conveyor") else (None, "")
    return Issue(text, kind, key, level="error")


def schema_issues(sc: Scenario) -> list[Issue]:
    """The scenario checked against its schema (values typed into fields included) as model-check errors."""
    try:
        Scenario.model_validate(sc.model_dump())
    except ValidationError as ex:
        return [describe_error(sc, tuple(e["loc"]), e["msg"]) for e in ex.errors()]
    return []


def validate_layout(sc: Scenario) -> list[str]:
    bad = schema_issues(sc)
    if bad:  # the layout checks below may need valid values: report the value errors first, alone
        return bad
    warns: list[str] = []
    L = sc.layout
    boxes = []
    for m in sc.machines:
        box = machine_rect(sc, m)
        boxes.append((m.id, box))
        if box[0] < 0 or box[1] < 0 or box[2] > L.width or box[3] > L.height:
            warns.append(Issue(f"{m.id} sticks out of the floor", "machine", m.id))
    for i, (a, ba) in enumerate(boxes):
        for b, bb in boxes[i + 1:]:
            if _overlap(ba, bb):
                warns.append(Issue(f"{a} overlaps {b}", "machine", a))
        for k, o in enumerate(L.obstacles):
            if _overlap(ba, (o.x, o.y, o.x + o.w, o.y + o.h)):
                warns.append(Issue(f"{a} overlaps an obstacle", "machine", a))
    for k, o in enumerate(L.obstacles):
        if o.x < 0 or o.y < 0 or o.x + o.w > L.width or o.y + o.h > L.height:
            warns.append(Issue(f"Obstacle {k + 1} sticks out of the floor", "obstacle", k))
    ps = PathService(sc)
    src = [(a.source_x, a.source_y) for a in sc.arrivals]
    sink = (sc.run.sink_x, sc.run.sink_y)
    for i, (x, y) in enumerate(src):
        if not (0 <= x <= L.width and 0 <= y <= L.height):
            warns.append(Issue(f"Source of {sc.arrivals[i].product} lies outside the floor", "source", i))
    if not (0 <= sink[0] <= L.width and 0 <= sink[1] <= L.height):
        warns.append(Issue("The sink (OUT) lies outside the floor", "sink", ""))
    for m in sc.machines:
        if not ps.is_free(*ps.access_point(m.id)):
            warns.append(Issue(f"The front (access side) of {m.id} is blocked or off the floor - turn or move it",
                               "machine", m.id))
    for i, s in enumerate(src):
        if not ps.is_free(*s) and 0 <= s[0] <= L.width and 0 <= s[1] <= L.height:
            warns.append(Issue(f"Source of {sc.arrivals[i].product} sits inside a wall or machine", "source", i))
    if not ps.is_free(*sink) and 0 <= sink[0] <= L.width and 0 <= sink[1] <= L.height:
        warns.append(Issue("The sink (OUT) sits inside a wall or machine", "sink", ""))
    warns += validate_routes(sc, ps)
    for a in L.wip_areas:
        ra = (a.x, a.y, a.x + a.w, a.y + a.h)
        if a.x < 0 or a.y < 0 or a.x + a.w > L.width or a.y + a.h > L.height:
            warns.append(Issue(f"WIP area {a.id} sticks out of the floor", "area", a.id))
        if not a.machines and not any(p.sink == a.id for p in sc.products):
            warns.append(Issue(f"WIP area {a.id} feeds no machine (only drawn, never used)", "area", a.id))
        if a.slot_w > a.w or a.slot_h > a.h:
            warns.append(Issue(f"WIP area {a.id}: pallet {a.slot_w:g} x {a.slot_h:g} m is larger than the area "
                               f"{a.w:g} x {a.h:g} m", "area", a.id))
        elif any(not (a.x - 1e-6 <= p.x - a.slot_w / 2 and p.x + a.slot_w / 2 <= a.x + a.w + 1e-6
                      and a.y - 1e-6 <= p.y - a.slot_h / 2 and p.y + a.slot_h / 2 <= a.y + a.h + 1e-6)
                 for p in a.floor_places()):
            warns.append(Issue(f"WIP area {a.id}: some pallet places stick out of the area", "area", a.id))
        if a.capacity and a.capacity > a.room():
            warns.append(Issue(f"WIP area {a.id}: capacity {a.capacity} > places x levels ({a.room()}) - "
                               f"cut to {a.room()}", "area", a.id))
        if a.pick_rule == "lane_block" and not a.lane_close_after:
            warns.append(Issue(f"WIP area {a.id}: lane block without 'close lane after' - a lane that never fills "
                               "is never emptied", "area", a.id))
        made_at = {p.routing[0].machine_type for p in sc.products if p.assembled}
        asm = [m for m in a.machines if any(x.id == m and x.type in made_at for x in sc.machines)]
        if asm and (a.min_dwell > 0 or a.pick_rule != "fifo" or a.lane_key != "none"):
            warns.append(Issue(f"WIP area {a.id}: min dwell / pick rule / lane key are not supported in front of "
                               f"assembly machine {asm[0]}", "area", a.id, level="error"))
        for mid, bb in boxes:
            if _overlap(ra, bb):
                warns.append(Issue(f"WIP area {a.id} overlaps {mid}", "area", a.id))
        for o in L.obstacles:
            if _overlap(ra, (o.x, o.y, o.x + o.w, o.y + o.h)):
                warns.append(Issue(f"WIP area {a.id} overlaps an obstacle", "area", a.id))
    taken = {}
    for c in L.conveyors:
        if (c.start, c.end) in taken:
            warns.append(Issue(f"Conveyors {taken[(c.start, c.end)]} and {c.id} join the same stations "
                               "(only the last is used)", "conveyor", c.id))
        taken[(c.start, c.end)] = c.id
        pts = ps.conveyor_points(c)
        if any(not (0 <= x <= L.width and 0 <= y <= L.height) for x, y in pts):
            warns.append(Issue(f"Conveyor {c.id} leaves the floor", "conveyor", c.id))
        if any(not ps.clear_line(pts[k], pts[k + 1]) for k in range(len(pts) - 1)):
            warns.append(Issue(f"Conveyor {c.id} runs through a machine or wall", "conveyor", c.id))
    warns += validate_generators(sc, ps)
    warns += validate_calendars(sc)
    for mp in sc.movers:  # drivers must be able to walk to their vehicles
        if not mp.driver_skill:
            continue
        homes = [(w.home_x, w.home_y) for w in sc.workers if mp.driver_skill in w.all_skills]
        if homes and not any(ps.reachable(h, (mp.home_x, mp.home_y)) for h in homes):
            warns.append(Issue(f"Mover pool {mp.id}: no {mp.driver_skill} driver can walk from home to its vehicles",
                               "mover", mp.id, level="error"))
    warns += validate_bom(sc)
    warns += validate_transport(sc)
    warns += validate_amounts(sc)
    warns += validate_supplies(sc, ps)
    warns = list(dict.fromkeys(warns))
    return sorted(warns, key=lambda w: not is_error(w))  # errors first


def validate_generators(sc: Scenario, ps: PathService) -> list[str]:
    """Generator machines: arrivals of their products, settings they ignore, output places."""
    warns: list[str] = []
    gens = [m for m in sc.machines if m.generator]
    L = sc.layout
    for m in sc.machines:
        if not m.generator and (m.campaign or m.output_slots is not None or m.start_offset):
            warns.append(Issue(f"{m.id}: campaign / output places / start offset only apply to a generator machine "
                               "(ignored)", "machine", m.id))
    for m in gens:
        if m.capacity != 1 or m.queue_capacity is not None:
            warns.append(Issue(f"Generator {m.id} fills one part at a time and takes no input - parallel jobs / "
                               "input buffer are ignored", "machine", m.id))
        n = m.output_slots or 1
        for k, (x, y) in enumerate(ps.output_places(m.id, n), 1):
            if not (0 <= x <= L.width and 0 <= y <= L.height) or not ps.is_free(x, y):
                warns.append(Issue(f"Generator {m.id}: output place {k} lies on a wall, a machine or off the floor - "
                                   "turn or move the machine", "machine", m.id))
                break
        if m.campaign and m.setup_time is None and len({it.product for it in m.campaign}) > 1:
            warns.append(Issue(f"Generator {m.id}: campaign changes product but has no setup (changeover) time",
                               "machine", m.id))
    for c in L.conveyors:
        if any(m.id == c.end for m in gens):
            warns.append(Issue(f"Conveyor {c.id} ends at generator {c.end}, which takes no input", "conveyor", c.id))
    made = {pid: [m.id for m in gens if pid in sc.generator_products(m)] for pid in {p.id for p in sc.products}}
    for i, a in enumerate(sc.arrivals):
        p = next((p for p in sc.products if p.id == a.product), None)
        if p is None or not p.routing:
            continue
        t = p.routing[0].machine_type
        if sc.generator_type(t):
            warns.append(Issue(f"Arrival of {a.product} is ignored: step 1 (type {t}) is done only by generator "
                               "machines, which make their parts themselves", "source", i))
        elif made.get(a.product):
            warns.append(Issue(f"Arrival of {a.product} goes to the non-generator {t} machines; generator(s) "
                               f"{', '.join(made[a.product])} also make {a.product}", "source", i))
    warns += _load_warnings(sc)
    return warns


def _load_warnings(sc: Scenario) -> list[Issue]:
    """Rough capacity check before a run. Load of a machine type = sum over the open-ended arrival
    streams of parts/min x routing visits x mean time on its machines / parallel jobs there. Above 100 %
    the parts pile up. Order streams (quantity), assembled products, rework loops, breaks and failures are
    left out, so the true load is at least this high."""
    rate: dict[str, float] = {}  # product -> parts per minute
    for a in sc.arrivals:
        mean = a.interarrival.mean()
        if a.quantity is None and mean > 0:
            rate[a.product] = rate.get(a.product, 0.0) + 1 / mean
    load: dict[str, float] = {}
    for p in sc.products:
        if p.id not in rate or p.assembled:
            continue
        for op in p.routing:
            ms = [m for m in sc.machines if m.type == op.machine_type and not m.generator]
            if not ms:
                continue
            try:
                work = sum(sc.mean_time(m, p.id) for m in ms) / len(ms)  # parts spread over the machines
            except ValueError:  # a machine without a time: reported elsewhere
                continue
            cap = sum(m.capacity for m in ms)
            load[op.machine_type] = load.get(op.machine_type, 0.0) + rate[p.id] * work / cap
    out = []
    for t, x in sorted(load.items()):
        if x > 1.0:
            n = sum(m.type == t and not m.generator for m in sc.machines)
            m0 = next(m.id for m in sc.machines if m.type == t and not m.generator)
            out.append(Issue(f"{t}: the arrivals need about {x * 100:.0f} % of its {n} machine(s) - parts will "
                             f"pile up (add a machine or parallel jobs, or slow the arrivals)", "machine", m0))
    return out


def validate_calendars(sc: Scenario) -> list[str]:
    """Unused calendars, breaks outside working time, nobody left to do a skill / drive a pool."""
    warns: list[str] = []
    users = {o.calendar for o in (*sc.machines, *sc.workers, *sc.movers) if o.calendar}
    week = 7 * 1440.0
    for c in sc.calendars:
        if c.id not in users:
            warns.append(Issue(f"Calendar {c.id} is used by no worker pool, mover pool or machine", "calendar", c.id))
        on = c.on_intervals(week + 1440)
        for a, d in c.breaks:
            if not any(x < day * 1440 + a + d and day * 1440 + a < y for day in range(8) for x, y in on):
                warns.append(Issue(f"Calendar {c.id}: break at {a // 60:02.0f}:{a % 60:02.0f} is never inside a shift "
                                   "(never taken)", "calendar", c.id))
        if not c.on_intervals(week):
            warns.append(Issue(f"Calendar {c.id} has no working time", "calendar", c.id))
    return warns


def _name(sc: Scenario, ref) -> str:
    kind, key = ref
    if kind == "obstacle":
        return f"Wall {key + 1}"
    if kind == "sink":
        return "OUT"
    return str(key)


def validate_routes(sc: Scenario, ps: PathService | None = None) -> list[str]:
    """Can parts, workers and movers get everywhere the routings send them?

    Follows every product from its sources (or its assembly machines) step by step: a part at a
    station can only go on to machines in the same floor region (or joined by a belt). Errors when
    a station has no way on, when no worker with the needed skill can walk to a machine that parts
    reach, when a mover pool of a transport rule cannot get to the pile it serves, or when a WIP
    area is cut off from its machine. A machine no part can reach gets a warning (it stays idle).
    Errors are grouped by the wall / machine that closes the way and point at it."""
    ps = ps or PathService(sc)
    sink = (sc.run.sink_x, sc.run.sink_y)
    ap = {m.id: ps.access_point(m.id) for m in sc.machines}
    by_type: dict[str, list[str]] = {}
    for m in sc.machines:
        if not m.generator:  # generators take no input
            by_type.setdefault(m.type, []).append(m.id)
    gens = [m for m in sc.machines if m.generator]
    belts = {(c.start, c.end): ps.conveyor_points(c) for c in sc.layout.conveyors}
    pools = {mp.id: mp for mp in sc.movers}
    label = {"SOURCE": "IN", "SINK": "OUT"}

    out_pt = [sink]  # the current product's exit (its own sink station or the run's sink)

    def point(st: str):
        return out_pt[0] if st == "SINK" else ap[st]

    def handling(frm: str, to_type: str) -> tuple[bool, list[str]]:
        """(is the leg managed by a rule - parts wait on a pile first?, who carries it: mover pools
        and / or OPERATOR; empty = the part moves on its own and may use a belt)."""
        r = sc.transport_rule(frm, to_type)
        if r is None or not r.managed:
            return False, []
        return True, [mv for mv in r.movers if mv != MOVER_SELF and not (mv == MOVER_OPERATOR and frm == "SOURCE")]

    def link(frm: str, here, to: str, movers: list[str]) -> bool:
        if ps.reachable(here, point(to)):
            return True
        b = belts.get((frm, to))
        return not movers and b is not None and ps.reachable(here, b[0]) and ps.reachable(b[-1], point(to))

    blocked: list[tuple[str, tuple, tuple, tuple]] = []  # (what, from point, to point, fallback ref)
    used: set[str] = set()  # machines parts can reach
    missed: dict[str, tuple] = {}  # machine -> a point that tried to reach it in vain
    kit_reach: dict[str, dict[str, set[str]]] = {}  # assembled product -> kit machine -> components reaching it
    prods = {p.id: p for p in sc.products}
    order, done = [], set()
    while len(order) < len(prods):
        ready = [p for p in sc.products if p.id not in done and all(c in done or c not in prods for c in p.components)]
        if not ready:
            break
        for p in ready:
            order.append(p)
            done.add(p.id)

    for p in order:
        par = sc.parent_of(p.id)
        out_pt[0] = ps.station_point(p.sink) if p.sink else sink
        if p.assembled:
            live = [mid for mid, comps in kit_reach.get(p.id, {}).items() if comps >= set(p.components)]
            if not live:
                if kit_reach.get(p.id):
                    first = by_type.get(p.routing[0].machine_type, [""])[0]
                    blocked.append((f"no {p.routing[0].machine_type} machine gets every component of {p.id}",
                                    ap.get(first, sink), ap.get(first, sink), ("product", p.id)))
                continue
            cur = [(mid, ap[mid]) for mid in live]
            steps = [o.machine_type for o in p.routing[1:]]
        else:
            cur = list(dict.fromkeys(("SOURCE", (a.source_x, a.source_y)) for a in sc.arrivals if a.product == p.id))
            steps = [o.machine_type for o in p.routing]
        starts = [(cur, steps)]
        binm = sc.bin_machines(p.id)
        if binm:  # full scrap bins start beside their machines with step 1
            starts.append(([(mid, ap[mid]) for mid in binm], steps))
        made = [g.id for g in gens if p.id in sc.generator_products(g)]
        if made:  # made by generators: start there with step 2
            used.update(made)
            starts.append(([(g, ap[g]) for g in made], steps[1:]))
            if steps and steps[0] not in by_type:
                starts.pop(0)  # its arrivals are ignored (generator-only type)
        tail = par.routing[0].machine_type if par else "SINK"
        for cur, steps in starts:
            for i, t in enumerate(steps + [tail]):
                last = i == len(steps)
                cands = ["SINK"] if t == "SINK" else by_type.get(t, [])
                if not cands:
                    cur = []
                    break
                nxt: list[str] = []
                for st, here in cur:
                    managed, movers = handling(st, t)
                    src = ps.pile_point(st, here) if managed else here
                    ok = [c for c in cands if link(st, src, c, movers)]
                    for c in cands:
                        if c not in ok and c != "SINK":
                            missed.setdefault(c, src)
                    if not ok:
                        to = cands[0] if len(cands) == 1 else f"any {t}"
                        blocked.append((f"part {p.id} can't get from {label.get(st, st)} to {label.get(to, to)}", src,
                                        point(cands[0]),
                                        ("sink", "") if t == "SINK" else ("machine", cands[0])))
                    for mv in movers:
                        pool = pools.get(mv)
                        if pool is not None and ok and not ps.reachable((pool.home_x, pool.home_y), src):
                            blocked.append((f"mover {mv} can't get from its home to {label.get(st, st)}",
                                            (pool.home_x, pool.home_y),
                                            src, ("mover", mv)))
                    nxt += [c for c in ok if c not in nxt]
                if last:
                    if par is not None:
                        for c in nxt:
                            kit_reach.setdefault(par.id, {}).setdefault(c, set()).add(p.id)
                    break
                used |= set(nxt)
                cur = [(c, ap[c]) for c in nxt]
    for p in sc.products:  # assembly machines that make something count as used
        if p.assembled:
            used |= {mid for mid, comps in kit_reach.get(p.id, {}).items() if comps >= set(p.components)}

    for p in sc.products:
        for k, op in enumerate(p.routing):
            if not op.skill:
                continue
            homes = [(w.home_x, w.home_y) for w in sc.workers if w.skill == op.skill]
            mids = by_type.get(op.machine_type, []) + ([g.id for g in gens if g.type == op.machine_type and
                                                         p.id in sc.generator_products(g)] if k == 0 else [])
            for mid in mids:
                if mid in used and homes and not any(ps.reachable(h, ap[mid]) for h in homes):
                    blocked.append((f"{op.skill} workers can't walk from their home to {mid}", homes[0], ap[mid],
                                    ("machine", mid)))
    for a in sc.layout.wip_areas:
        c = (a.x + a.w / 2, a.y + a.h / 2)
        for mid in a.machines:
            if mid in used and mid in ap and not ps.reachable(c, ap[mid]):
                blocked.append((f"WIP area {a.id} is cut off from {mid}", c, ap[mid], ("area", a.id)))

    groups: dict[tuple, list[str]] = {}  # (ref, blamed?) -> what is blocked
    for what, a, b, fallback in blocked:
        bl = ps.blockers(a, b)
        whats = groups.setdefault((bl[0], True) if bl else (fallback, False), [])
        if what not in whats:
            whats.append(what)
    out: list[str] = []
    gap = 2 * sc.layout.cell
    for (ref, blamed), whats in groups.items():
        more = f" (and {len(whats) - 1} more)" if len(whats) > 1 else ""
        if blamed:
            text = f"{_name(sc, ref)} blocks the way - {whats[0]}{more}. Open a gap of at least {gap:g} m or move it."
        else:
            text = f"No way through - {whats[0]}{more}. Walls and machines close it in."
        out.append(Issue(text, ref[0], ref[1], level="error"))
    if out:
        return out  # idle machines are only a consequence - fix the blocked ways first
    routed = {o.machine_type for p in sc.products for o in p.routing}
    for m in sc.machines:
        if m.type in routed and m.id not in used and m.id in missed:
            bl = ps.blockers(missed[m.id], ap[m.id])
            why = f" ({_name(sc, bl[0])} is in the way)" if bl else ""
            out.append(Issue(f"No part can reach {m.id}{why} - it stays idle", "machine", m.id))
    return out



def transport_legs(sc: Scenario) -> set[tuple[str, str]]:
    """(from machine type or SOURCE, to machine type or SINK) for every leg in the routings / BOMs."""
    legs = set()
    for p in sc.products:
        steps = [o.machine_type for o in p.routing]
        par = sc.parent_of(p.id)
        tail = par.routing[0].machine_type if par else "SINK"
        bins = {m.type for m in sc.machines if m.scrap_product == p.id}
        for t in bins:  # full scrap bins start beside their machine
            legs.add((t, (steps + [tail])[0]))
        if p.assembled or (bins and not any(a.product == p.id for a in sc.arrivals)):
            seq = steps + [tail]  # created on its first step / beside a bin machine
        else:
            seq = ["SOURCE"] + steps + [tail]
            if any(m.generator and p.id in sc.generator_products(m) for m in sc.machines):
                seq = steps + [tail]  # made by a generator on step 1
                if steps and not sc.generator_type(steps[0]) and any(a.product == p.id for a in sc.arrivals):
                    legs.add(("SOURCE", steps[0]))
        legs |= set(zip(seq[:-1], seq[1:]))
    types = {m.id: m.type for m in sc.machines}
    legs |= {(su.item, types[su.machine]) for su in sc.supplies if su.machine in types}  # deliveries
    return legs


def validate_transport(sc: Scenario) -> list[str]:
    """Soft checks for transport rules: rules that never apply, OPERATOR at the source,
    mover pools nobody uses."""
    warns: list[str] = []
    mtype = {m.id: m.type for m in sc.machines}
    legs = transport_legs(sc)
    for i, r in enumerate(sc.transport, 1):
        st = mtype.get(r.start, r.start)
        hits = [(a, b) for a, b in legs if st in ("*", a) and r.end in ("*", b)]
        if not hits:
            warns.append(Issue(f"Transport rule {i} ({r.start} -> {r.end}) matches no leg of any routing", "rule", i - 1))
        if "OPERATOR" in r.movers and any(a == "SOURCE" for a, _ in hits):
            warns.append(Issue(f"Transport rule {i}: legs from SOURCE have no operator - those parts move on their own",
                               "rule", i - 1))
        room = [m.queue_capacity for m in sc.machines if m.type == r.end and m.queue_capacity]
        room += [a.size() for a in sc.layout.wip_areas if any(sc.machines[i].type == r.end
                                                               for i, m in enumerate(sc.machines) if m.id in a.machines)]
        if room and r.batch > min(room):
            warns.append(Issue(f"Transport rule {i}: batch {r.batch} is larger than the room in front of {r.end} "
                               f"({min(room)}) - the batch is carried in several trips", "rule", i - 1))
    used = {m for r in sc.transport for m in r.movers}
    for mp in sc.movers:
        if mp.id not in used:
            warns.append(Issue(f"Mover pool {mp.id} is in no transport rule (never used)", "mover", mp.id))
    stacked = {m.type: a for a in sc.layout.wip_areas if a.levels > 1 for m in sc.machines if m.id in a.machines}
    flat = {mp.id for mp in sc.movers if not mp.can_stack}
    for i, r in enumerate(sc.transport, 1):
        a = stacked.get(r.end) if r.end != "*" else next(iter(stacked.values()), None)
        hit = sorted(flat & set(r.movers))
        if a is not None and hit:
            warns.append(Issue(f"Transport rule {i}: {', '.join(hit)} cannot stack - in WIP area {a.id} it uses only "
                               "empty floor places (upper levels stay for vehicles that can stack)", "rule", i - 1))
    return warns


def supply_rate(sc: Scenario, product: str) -> float:
    """Expected parts per hour of `product` (arrivals, or made by its own assembly)."""
    p = next((p for p in sc.products if p.id == product), None)
    dead = p is not None and bool(p.routing) and sc.generator_type(p.routing[0].machine_type)
    rate = 0.0 if dead else sum(60.0 / a.interarrival.mean() for a in sc.arrivals
                                if a.product == product and a.interarrival.mean() > 0)
    for m in sc.machines:  # generators: fill rate x share of the campaign spent on this product
        if m.generator and product in sc.generator_products(m):
            fill = sc.mean_time(m, product)
            items = m.campaign
            if not items:
                share = 1.0
            elif all(it.duration for it in items):
                share = sum(it.duration for it in items if it.product == product) / sum(it.duration for it in items)
            else:
                share = sum(1 for it in items if it.product == product) / len(items)
            rate += 60.0 / fill * share if fill > 0 else 0.0
    if p is not None and p.assembled:
        kits = min(supply_rate(sc, c) / q for c, q in p.components.items())
        rate += kits * sc.kits_out(p)
    return rate


def validate_supplies(sc: Scenario, ps: PathService) -> list[str]:
    """Depots on the floor and joined to their machine; the use attribute on the machine's products; the
    vehicles of a delivery rule able to reach the depot."""
    warns: list[str] = []
    L = sc.layout
    for su in sc.supplies:
        depot = (su.source_x, su.source_y)
        name = f"Supply {su.item} at {su.machine}"
        if not (0 <= depot[0] <= L.width and 0 <= depot[1] <= L.height) or not ps.is_free(*depot):
            warns.append(Issue(f"{name}: the depot lies off the floor or inside a wall / machine", "machine",
                               su.machine, level="error"))
            continue
        if not ps.reachable(depot, ps.access_point(su.machine)):
            warns.append(Issue(f"{name}: no way from the depot to {su.machine}", "machine", su.machine, level="error"))
        m = next(m for m in sc.machines if m.id == su.machine)
        if su.use_attr:
            prods = (sc.generator_products(m) if m.generator else
                     [p.id for p in sc.products if any(op.machine_type == m.type for op in p.routing)])
            for pid in prods:
                if su.use_attr not in sc.attr_names(pid):
                    warns.append(Issue(f"{name}: use is counted per {su.use_attr}, but product {pid} has no "
                                       f"{su.use_attr} amount - it uses none", "machine", su.machine))
        r = sc.transport_rule(su.item, m.type)
        for mv in (r.movers if r is not None and r.managed else {}):
            pool = next((p for p in sc.movers if p.id == mv), None)
            if pool is not None and not ps.reachable((pool.home_x, pool.home_y), depot):
                warns.append(Issue(f"{name}: mover {mv} can't get from its home to the depot", "mover", mv,
                                   level="error"))
    return warns


def validate_amounts(sc: Scenario) -> list[str]:
    """Rate machines need the attribute on every product they work on; splitting by amount needs it in
    the kit; scrap needs amounts to take from."""
    warns: list[str] = []
    for m in sc.machines:
        if not m.rate_attr:
            continue
        prods = (sc.generator_products(m) if m.generator else
                 [p.id for p in sc.products if any(op.machine_type == m.type for op in p.routing)])
        for pid in prods:
            if m.rate_attr not in sc.attr_names(pid):
                warns.append(Issue(f"{m.id} works by {m.rate_attr} per minute, but product {pid} has no "
                                   f"{m.rate_attr} amount - give it one (Products) or clear the rate", "machine", m.id,
                                   level="error"))
    for p in sc.products:
        if p.split and p.assembled and p.split[0] not in sc.attr_names(p.id):
            warns.append(Issue(f"Product {p.id} splits by {p.split[0]}, but its components carry no {p.split[0]} - "
                               "each kit makes one part", "product", p.id))
        if any(op.scrap_rate > 0 for op in p.routing) and not sc.attr_names(p.id):
            warns.append(Issue(f"Product {p.id} has scrap on a step but no amounts (attributes) to lose - "
                               "the scrap has no effect", "product", p.id))
    return warns


def validate_bom(sc: Scenario) -> list[str]:
    """Soft checks for assemblies: missing supply, feed imbalance, small WIP areas."""
    warns: list[str] = []
    for p in sc.products:
        if not p.assembled:
            continue
        for c in p.components:
            if supply_rate(sc, c) == 0:
                warns.append(Issue(f"Assembly {p.id}: component {c} is never supplied (no arrivals, not assembled) "
                                   f"- no {p.id} will be made", "product", p.id))
        kits = {c: supply_rate(sc, c) / q for c, q in p.components.items()}
        lo = min(kits.values())
        if lo > 0:
            for c, r in kits.items():
                if r > 1.5 * lo:
                    slow = min(kits, key=kits.get)
                    warns.append(Issue(f"Assembly {p.id}: {c} supplies {r:.1f} kits/h but {slow} only {lo:.1f} - "
                                       f"{c} will pile up" + ("" if p.kit_buffer else " (no kit_buffer limit)"),
                                       "product", p.id))
        size = sum(p.components.values())
        for mr in (m for m in sc.machines if m.type == p.routing[0].machine_type):
            a = sc.area_for(mr.id)
            if a is not None and a.size() < size:
                warns.append(Issue(f"WIP area {a.id} holds {a.size()} parts, less than one {p.id} kit ({size}) - "
                                   "the rest waits at the machine", "area", a.id))
    return warns
