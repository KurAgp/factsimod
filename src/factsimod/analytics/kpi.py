"""KPIs computed only from the event log (never from engine internals)."""
from __future__ import annotations

import pandas as pd

from factsimod.engine.core import SimResult


def kpis(res: SimResult) -> dict:
    df = res.log.to_frame()
    H, W = res.horizon, res.scenario.run.warmup
    out: dict = {"horizon": H}
    if df.empty:
        return out
    parts = df[df.etype == "part"]
    arrive = parts[parts.event == "arrive"]
    # lead time starts at the earliest arrival of any component (attrs.born) for assembled parts
    arr = pd.Series([a.get("born", t) for a, t in zip(arrive["attrs"], arrive.t)], index=arrive.entity, dtype=float)
    exits = parts[parts.event == "exit"]
    bins = {e for e, a in zip(arrive.entity, arrive["attrs"]) if "bin" in a}  # full scrap bins: no product
    done = exits[~exits.entity.isin(bins)] if bins else exits
    ext = done.set_index("entity").t
    ext = ext[ext >= W]
    out["throughput"] = int(len(ext))
    out["throughput_per_hour"] = len(ext) / max(H - W, 1e-9) * 60
    ex_prod = done[done.t >= W]["attrs"].apply(lambda a: a.get("product"))
    out["throughput_by_product"] = {str(k): int(v) for k, v in ex_prod.value_counts().sort_index().items()}
    ct = (ext - arr.reindex(ext.index)).dropna()
    out["cycle_time_mean"] = float(ct.mean()) if len(ct) else None
    consumed = parts[parts.event == "consume"]
    out["wip_end"] = int(len(arrive) - len(exits) - len(consumed))

    # machine utilisation (busy time clipped to [warmup, horizon] / capacity)
    util = {}
    m = df[(df.etype == "machine") & (df.event == "start")]
    for mach in res.scenario.machines:
        s = m[m.entity == mach.id]
        busy = ((s.t + s.dur).clip(upper=H) - s.t.clip(lower=W)).clip(lower=0).sum()
        util[mach.id] = float(busy / ((H - W) * mach.capacity))
    out["machine_utilisation"] = util

    # machine downtime (breakdowns) as share of the observed window
    d = df[(df.etype == "machine") & (df.event == "down")]
    out["machine_downtime"] = {
        mach.id: float(((x := d[d.entity == mach.id]).t + x.dur).clip(upper=H).sub(x.t.clip(lower=W)).clip(lower=0).sum()
                       / (H - W))
        for mach in res.scenario.machines}

    b = df[(df.etype == "machine") & (df.event == "blocked")]
    out["machine_blocked"] = {
        mach.id: float(((x := b[b.entity == mach.id]).t + x.dur).clip(upper=H).sub(x.t.clip(lower=W)).clip(lower=0).sum()
                       / (H - W))
        for mach in res.scenario.machines}

    # queueing: mean wait per machine
    wt = waiting_times(res)
    out["wait_mean_by_machine"] = {k: float(v) for k, v in wt.groupby(level="loc").mean().items()}

    # worker walking distance
    w = df[(df.etype == "worker") & (df.event == "move")]
    out["worker_walk_m"] = {k: float(v) for k, v in w.groupby("entity")["attrs"].apply(lambda s: sum(a["dist"] for a in s)).items()}
    # part handling distance
    pm = parts[parts.event == "move"]
    out["part_travel_m_total"] = float(sum(a["dist"] for a in pm["attrs"]))

    # work in process: time-averaged and peak, whole system and per WIP area
    wip = parts[parts.event.isin(["arrive", "exit", "consume"])]
    out["wip_mean"], out["wip_max"] = _time_avg([(r.t, 1 if r.event == "arrive" else -1) for r in wip.itertuples()], W, H)
    areas = {}
    ar = parts[parts.event.isin(["area_in", "area_out"])]
    lane_ev = df[df.etype == "area"]
    for a in res.scenario.layout.wip_areas:
        g = ar[ar["loc"] == a.id]
        steps = [(r.t, 1 if r.event == "area_in" else -1) for r in g.itertuples()]
        mean, mx = _time_avg(steps, W, H)
        cap = a.size()
        areas[a.id] = {"mean": mean, "max": mx, "p95": _time_quantile(steps, 0.95, W, H), "capacity": cap,
                       "full_share": _time_at_least(steps, cap, W, H), "visits": int((g.event == "area_in").sum()),
                       **_area_places(a, g, W, H), **_area_rules(a, g, lane_ev[lane_ev["loc"] == a.id], W, H)}
    out["wip_areas"] = areas
    s = df[(df.etype == "machine") & (df.event == "starved")]
    sup = s["attrs"].apply(lambda a: a.get("reason") == "supply") if len(s) else s.t.astype(bool)
    s, s_sup = s[~sup], s[sup]  # waits for consumables are reported under supplies
    out["machine_not_ready"] = {
        mach.id: float(((x := s[s.entity == mach.id]).t + x.dur).clip(upper=H).sub(x.t.clip(lower=W)).clip(lower=0).sum()
                       / (H - W))
        for mach in res.scenario.machines}
    # conveyors: parts carried and mean ride time
    conv = {}
    for c in res.scenario.layout.conveyors:
        rides = pm[pm["attrs"].apply(lambda a, cid=c.id: a.get("via") == cid)]
        conv[c.id] = {"parts": int(len(rides)), "ride_mean": float(rides.dur.mean()) if len(rides) else None}
    out["conveyors"] = conv
    out["assembly"] = _assembly(res.scenario, parts, W)
    a = df[(df.etype == "machine") & (df.event == "away")]
    out["machine_away"] = {
        mach.id: float(((x := a[a.entity == mach.id]).t + x.dur).clip(upper=H).sub(x.t.clip(lower=W)).clip(lower=0).sum()
                       / (H - W))
        for mach in res.scenario.machines}
    off = _off_intervals(df, H)
    span = max(H - W, 1e-9)
    out["machine_available"] = {mach.id: 1 - _clip_sum(off.get(mach.id, []), W, H) / span
                                for mach in res.scenario.machines}
    out["machine_utilisation_available"] = {
        mid: (u / out["machine_available"][mid] if out["machine_available"][mid] > 1e-9 else 0.0)
        for mid, u in util.items()}
    out["transport"] = _transport(res.scenario, df, parts, W, H)
    if off:
        _add_availability(out["transport"], off, W, H)
        out["breaks"] = _breaks(res.scenario, df, parts, off, W, H)
    out["generators"] = _generators(res.scenario, df, parts, W, H)
    if out["generators"]:
        out["generated"] = sum(g["made"] for g in out["generators"].values())
    amt = _amounts(df, parts, W, H)
    if amt:
        out["amounts"] = amt
    if res.scenario.supplies:
        out["supplies"] = _supplies(res.scenario, df, parts, s_sup, W, H)
    sc = res.scenario
    if any(m.pm_every for m in sc.machines):  # planned maintenance (an `off` with reason maintenance)
        out["machine_maintenance"] = {m.id: _clip_sum([iv for iv in off.get(m.id, []) if iv[2] == "maintenance"], W, H)
                                      / span for m in sc.machines}
    rt = _routing(sc, parts, W)
    if rt:
        out["routing"] = rt
        n_ex = sum(v["exits"] for v in rt.values())
        out["first_pass_yield"] = sum(v["first_pass"] for v in rt.values()) / n_ex if n_ex else None
    if sc.orders:
        out["orders"] = _orders(sc, parts, H)
        out.update(_order_summary(out["orders"]))
    out["oee"] = _oee(sc, df, out, W, H)
    out["bottleneck"] = _bottleneck(sc, df, W, H)
    cost = _cost(sc, out, parts, off, W, H)
    if cost:
        out["cost"] = cost
        out["cost_total"], out["cost_per_part"] = cost["total"], cost["per_part"]
        out["abc"] = _abc(sc, df, parts, out, W, H)
    return out


# ------------------------------------------------------------------ rework / branching
def _routing(sc, parts: pd.DataFrame, W: float) -> dict:
    """Per product: parts sent back (rework) or ahead (skip) by `Operation.goto`, per step move, and the
    first-pass yield = finished parts that were never sent back / finished parts (after warm-up)."""
    fin = parts[(parts.event == "finish") & (parts.t >= W)]
    nxt = fin["attrs"].apply(lambda a: a.get("next"))
    if not nxt.notna().any():
        return {}
    allfin = parts[parts.event == "finish"]
    back = allfin["attrs"].apply(lambda a: a.get("next") is not None and a["next"] <= a.get("op", 0) + 1)
    reworked = set(allfin[back].entity)
    ex = parts[(parts.event == "exit") & (parts.t >= W)]
    out: dict = {}
    for p in sc.products:
        if not any(op.goto for op in p.routing):
            continue
        g = fin[fin["attrs"].apply(lambda a, pid=p.id: a.get("product") == pid)]
        moves: dict[str, int] = {}
        rework = skip = 0
        for a in g["attrs"]:
            if a.get("next") is None:
                continue
            frm, to = a.get("op", 0) + 1, a["next"]
            moves[f"{frm}>{to}"] = moves.get(f"{frm}>{to}", 0) + 1
            if to <= frm:
                rework += 1
            else:
                skip += 1
        e = ex[ex["attrs"].apply(lambda a, pid=p.id: a.get("product") == pid)]
        first = int((~e.entity.isin(reworked)).sum())
        out[p.id] = {"rework": rework, "skip": skip, "moves": moves,
                     "reworked_parts": len({x for x in reworked if x in set(g.entity)}),
                     "exits": int(len(e)), "first_pass": first,
                     "first_pass_yield": first / len(e) if len(e) else None}
    return out


# ------------------------------------------------------------------ orders
def _orders(sc, parts: pd.DataFrame, H: float) -> dict:
    """Per order (arrival streams sharing an order id): released parts, done when every part of it (and
    every part assembled from them) has left or been used; completion, lead time, lateness vs due."""
    arr = parts[parts.event == "arrive"]
    tag = arr["attrs"].apply(lambda a: a.get("order"))
    ended = parts[parts.event.isin(["exit", "consume"])].groupby("entity").t.max()
    exits = parts[parts.event == "exit"]
    ex_tag = exits["attrs"].apply(lambda a: a.get("order"))
    out: dict = {}
    for oid, lines in sc.orders.items():
        mine = arr[tag == oid]
        qty = sum(a.quantity or 0 for a in lines)
        released = int((mine["loc"] == "source").sum())
        release = min(a.start for a in lines)
        dues = [a.due for a in lines if a.due is not None]
        due = min(dues) if dues else None
        ids = list(mine.entity)
        left = [i for i in ids if i not in ended.index]
        done = released >= qty and not left and bool(ids)
        t_done = float(ended.reindex(ids).max()) if done else None
        late = (t_done - due if done else (H - due if H > due else None)) if due is not None else None
        out[oid] = {"products": ", ".join(dict.fromkeys(a.product for a in lines)), "qty": qty, "released": released,
                    "out": int((ex_tag == oid).sum()), "release": release, "due": due, "done": done,
                    "completion": t_done, "lead_time": t_done - release if done else None,
                    "lateness": late, "on_time": bool(done and (due is None or t_done <= due + 1e-9))}
    return out


def _order_summary(orders: dict) -> dict:
    with_due = [v for v in orders.values() if v["due"] is not None]
    tard = [max(0.0, v["lateness"] or 0.0) for v in with_due]
    lead = [v["lead_time"] for v in orders.values() if v["lead_time"] is not None]
    return {"orders_done": sum(v["done"] for v in orders.values()), "orders_total": len(orders),
            "orders_on_time_share": sum(v["on_time"] for v in with_due) / len(with_due) if with_due else None,
            "orders_late": sum(not v["on_time"] for v in with_due),
            "order_tardiness_mean": sum(tard) / len(tard) if tard else None,
            "order_lead_time_mean": sum(lead) / len(lead) if lead else None}


# ------------------------------------------------------------------ OEE
def _oee(sc, df: pd.DataFrame, out: dict, W: float, H: float) -> dict:
    """OEE = availability x performance x quality per machine, over its planned time (window minus
    calendar breaks and planned maintenance).
    availability = (planned - failures - changeovers) / planned; performance = processing time (per slot,
    setup included) / that run time - idle, starved, blocked and operator-away time are its losses;
    quality = finished parts that were neither sent back (rework) nor lost as scrap (scrap_rate)."""
    span = max(H - W, 1e-9)
    mach = df[df.etype == "machine"]
    co = mach[mach.event == "changeover"]
    fin = mach[(mach.event == "finish") & (mach.t >= W)]
    rate = {(p.id, k): op.scrap_rate for p in sc.products for k, op in enumerate(p.routing)}
    res = {}
    for m in sc.machines:
        planned = span * out["machine_available"][m.id]
        down = span * out["machine_downtime"][m.id]
        chg = float(_clip(co[co.entity == m.id], W, H).sum())
        run = max(planned - down - chg, 0.0)
        busy = span * out["machine_utilisation"][m.id]
        good = n = 0.0
        for a in fin[fin.entity == m.id]["attrs"]:
            k = a.get("op", 0)
            per = len(a.get("parts") or [1])
            back = a.get("next") is not None and a["next"] <= k + 1
            good += per * (0.0 if back else 1.0 - rate.get((a.get("product"), k), 0.0))
            n += per
        A = run / planned if planned > 1e-9 else 0.0
        P = min(1.0, busy / run) if run > 1e-9 else 0.0
        Q = good / n if n else 1.0
        res[m.id] = {"availability": A, "performance": P, "quality": Q, "oee": A * P * Q}
    return res


# ------------------------------------------------------------------ bottleneck (active period method)
def _merge(iv: list[tuple[float, float]]) -> list[list[float]]:
    out: list[list[float]] = []
    for a, b in sorted(iv):
        if out and a <= out[-1][1] + 1e-9:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _overlap(xs: list[list[float]], ys: list[list[float]]) -> float:
    """Length of the intersection of two merged, sorted interval lists."""
    i = j = 0
    tot = 0.0
    while i < len(xs) and j < len(ys):
        tot += max(0.0, min(xs[i][1], ys[j][1]) - max(xs[i][0], ys[j][0]))
        if xs[i][1] < ys[j][1]:
            i += 1
        else:
            j += 1
    return tot


def _bottleneck(sc, df: pd.DataFrame, W: float, H: float) -> dict:
    """Active period method (Roser): a machine is active while processing, under repair or changing over
    (waiting for parts, blocked, off and operator-away are inactive). At each moment the machine in the
    longest current active period is the bottleneck; where the periods of two successive bottlenecks
    overlap the bottleneck is shifting (counted for both), otherwise it is the sole bottleneck."""
    span = max(H - W, 1e-9)
    act = df[(df.etype == "machine") & df.event.isin(["start", "down", "changeover"])]
    periods: dict[str, list[list[float]]] = {}
    for mid, g in act.groupby("entity"):
        ps = [p for p in _merge(list(zip(g.t, g.t + g.dur))) if p[1] > W and p[0] < H]
        if ps:
            periods[mid] = ps
    evs = sorted((min(max(t, W), H), kind, mid, i) for mid, ps in periods.items() for i, (a, b) in enumerate(ps)
                 for t, kind in ((a, 1), (b, 0)))
    active: dict[str, int] = {}
    chain: list[list] = []  # [machine, period index, from, to]
    last = W
    for t, kind, mid, i in evs:
        if t > last and active:
            bm = max(active, key=lambda x: (periods[x][active[x]][1] - periods[x][active[x]][0], x))
            if chain and chain[-1][0] == bm and chain[-1][1] == active[bm] and chain[-1][3] >= last - 1e-9:
                chain[-1][3] = t
            else:
                chain.append([bm, active[bm], last, t])
        last = max(last, t)
        if kind:
            active[mid] = i
        elif active.get(mid) == i:
            del active[mid]
    moment: dict[str, list] = {}
    shift: dict[str, list] = {}
    for c in chain:
        moment.setdefault(c[0], []).append([c[2], c[3]])
    for c1, c2 in zip(chain, chain[1:]):
        if c1[0] == c2[0]:
            continue
        a1, b1 = periods[c1[0]][c1[1]]
        a2, b2 = periods[c2[0]][c2[1]]
        o = (max(a1, a2, W), min(b1, b2, H))
        if o[1] > o[0]:
            shift.setdefault(c1[0], []).append(list(o))
            shift.setdefault(c2[0], []).append(list(o))
    res = {}
    for m in sc.machines:
        mo, sh = _merge(moment.get(m.id, [])), _merge(shift.get(m.id, []))
        mo_len = sum(b - a for a, b in mo)
        sole = max(0.0, mo_len - _overlap(mo, sh))
        shf = sum(b - a for a, b in sh)
        res[m.id] = {"sole": sole / span, "shifting": shf / span, "total": (sole + shf) / span,
                     "active": sum(min(b, H) - max(a, W) for a, b in periods.get(m.id, [])) / span}
    main = max(res, key=lambda x: res[x]["total"]) if res and max(v["total"] for v in res.values()) > 0 else None
    return {"machines": res, "main": main}


# ------------------------------------------------------------------ cost
def _cost(sc, out: dict, parts: pd.DataFrame, off: dict, W: float, H: float) -> dict | None:
    """Costs over the observed window: machines, people and vehicles per available hour (calendar breaks
    and planned maintenance not charged), material of the parts entering, and WIP holding (avg WIP x hours
    x run.wip_cost_hour). Per part = total / finished parts."""
    types = {t.id: t.cost_hour for t in sc.machine_types}
    pcost = {p.id: p.cost for p in sc.products if not p.assembled}
    if not (any(types.values()) or any(w.cost_hour for w in sc.workers) or any(m.cost_hour for m in sc.movers)
            or any(pcost.values()) or sc.run.wip_cost_hour):
        return None
    hours = max(H - W, 0.0) / 60
    span = max(H - W, 1e-9)

    def avail(ent: str) -> float:
        return 1 - _clip_sum(off.get(ent, []), W, H) / span

    by_machine = {m.id: types.get(m.type, 0.0) * hours * out["machine_available"][m.id] for m in sc.machines}
    by_people = {w.id: sum(w.cost_hour * hours * avail(f"{w.id}-{k + 1}") for k in range(w.count))
                 for w in sc.workers if w.cost_hour}
    by_vehicle = {v.id: sum(v.cost_hour * hours * avail(f"{v.id}-{k + 1}") for k in range(v.count))
                  for v in sc.movers if v.cost_hour}
    arr = parts[(parts.event == "arrive") & (parts.t >= W)]
    prod = arr["attrs"].apply(lambda a: None if "bin" in a else a.get("product"))
    by_material = {pid: float(c * (prod == pid).sum()) for pid, c in pcost.items() if c}
    wip = out.get("wip_mean", 0.0) * hours * sc.run.wip_cost_hour
    parts_ = {"machines": sum(by_machine.values()), "people": sum(by_people.values()),
              "vehicles": sum(by_vehicle.values()), "material": sum(by_material.values()), "wip_holding": wip}
    total = sum(parts_.values())
    n = out.get("throughput", 0)
    return {**parts_, "total": total, "per_part": total / n if n else None, "by_machine": by_machine,
            "by_people": by_people, "by_vehicle": by_vehicle, "by_material": by_material}


# ------------------------------------------------------------------ ABC (time-driven activity based costing)
ABC_ACTIVITIES = ("material", "process", "setup", "labour", "transport", "rework")


def _abc(sc, df: pd.DataFrame, parts: pd.DataFrame, out: dict, W: float, H: float) -> dict:
    """Time-driven ABC from the cost rates. Every resource minute a part uses goes to that part at the
    resource's rate: machine `start` (process; `attrs.setup` minutes as setup; a step the part already
    passed as rework), its worker (labour), the vehicle and driver of its trip incl. handling (transport; a
    trip's cost split over the parts of `attrs.trip`, an operator trip = the machine's `away` time).
    Travel without a part (empty vehicle, worker walking) and a generator changeover go to the unit's next
    job. Material = Product.cost on entry. Assembled parts carry their components' costs (`consume`).
    Unit cost per product / order = mean over the parts finished in [warmup, horizon] of their whole
    history. WIP holding (time in system x run.wip_cost_hour) is reported beside it, not in it. Spending in
    the window that reached no part (idle, off, unassigned travel) is `unallocated`, so
    finished + unfinished + support + unallocated = cost total - WIP holding."""
    mtype = {t.id: t.cost_hour for t in sc.machine_types}
    m_rate = {m.id: mtype.get(m.type, 0.0) / 60 / max(m.capacity, 1) for m in sc.machines}
    w_rate = {w.id: w.cost_hour / 60 for w in sc.workers}
    v_rate = {v.id: v.cost_hour / 60 for v in sc.movers}
    p_cost = {p.id: p.cost for p in sc.products if not p.assembled}
    cost: dict = {}  # part -> activity -> cost (whole history)
    in_win: dict = {}  # part -> cost spent in [W, H]
    pend: dict = {}  # unit -> [(cost, t0, t1)] waiting for its next job

    def unit_rate(unit: str, rates: dict) -> float:
        return rates.get(str(unit).rsplit("-", 1)[0], 0.0)

    def put(pids: list, act: str, c: float, t0: float, t1: float) -> None:
        if not pids or c == 0:
            return
        share = c / len(pids)
        frac = (max(0.0, min(t1, H) - max(t0, W)) / (t1 - t0)) if t1 > t0 else float(W <= t0 <= H)
        for p in pids:
            acts = cost.setdefault(p, {})
            acts[act] = acts.get(act, 0.0) + share
            in_win[p] = in_win.get(p, 0.0) + share * frac

    def flush(unit, pids: list, act: str) -> None:
        for c, t0, t1 in pend.pop(unit, []):
            put(pids, act, c, t0, t1)

    trip_parts: dict = {}
    for r in parts[parts.event == "pickup"].itertuples():
        if "trip" in r.attrs:
            trip_parts.setdefault(r.attrs["trip"], []).append(r.entity)
    seen: dict = {}  # part -> highest step processed (rework = a step at or below it)
    last_act: dict = {}  # machine -> activity of its running job (a resumed piece continues it)
    rel = df[((df.etype == "part") & (df.event == "arrive"))
             | ((df.etype == "machine") & df.event.isin(["start", "changeover", "away"]))
             | (df.etype.isin(["mover", "worker"]) & (df.event == "move"))]
    for r in rel.itertuples():
        a, e, t, dur = r.attrs, r.entity, r.t, r.dur if r.dur == r.dur else 0.0
        if r.etype == "part" and r.event == "arrive" and "bin" not in a and "from" not in a:
            put([e], "material", p_cost.get(a.get("product"), 0.0), t, t)
        elif r.etype == "machine" and r.event == "start":
            pids = a.get("parts") or [a.get("part")]
            if a.get("resume"):
                act = last_act.get(e, "process")
            else:
                k = a.get("op", 0)
                act = "rework" if any(seen.get(p, -1) >= k for p in pids) else "process"
                for p in pids:
                    seen[p] = max(seen.get(p, -1), k)
                last_act[e] = act
            s = min(a.get("setup", 0.0), dur)
            rate = m_rate.get(e, 0.0)
            flush(e, pids, "setup")
            put(pids, "setup", s * rate, t, t + s)
            put(pids, act, (dur - s) * rate, t + s, t + dur)
            if a.get("worker"):
                w = a["worker"]
                flush(w, pids, "labour")
                put(pids, "rework" if act == "rework" else "labour", dur * unit_rate(w, w_rate), t, t + dur)
        elif r.etype == "machine" and r.event == "changeover":
            pend.setdefault(e, []).append((dur * m_rate.get(e, 0.0), t, t + dur))
        elif r.etype == "machine" and r.event == "away":
            put(trip_parts.get(a.get("trip"), []), "transport", dur * m_rate.get(e, 0.0), t, t + dur)
        elif r.event == "move" and r.etype in ("mover", "worker"):
            if r.etype == "mover" and a.get("role") == "operator":
                continue  # the machine's `away` time
            h = a.get("handling", 0.0) if a.get("load") else 0.0
            t0, t1 = t - h / 2, t + dur + h / 2
            units = [(e, unit_rate(e, v_rate if r.etype == "mover" else w_rate))]
            if a.get("driver"):
                units.append((a["driver"], unit_rate(a["driver"], w_rate)))
            pids = trip_parts.get(a.get("trip"), []) if a.get("load") else []
            for u, rate in units:
                if pids:
                    flush(u, pids, "transport")
                    put(pids, "transport", (dur + h) * rate, t0, t1)
                elif rate:
                    pend.setdefault(u, []).append(((dur + h) * rate, t0, t1))
    # assembled parts carry their components' costs (in time order, so sub-assemblies come in full)
    for r in parts[parts.event == "consume"].itertuples():
        into = r.attrs.get("into") or []
        if not into:
            continue
        for act, c in cost.get(r.entity, {}).items():
            for nid in into:
                acts = cost.setdefault(nid, {})
                acts[act] = acts.get(act, 0.0) + c / len(into)
        spent = in_win.pop(r.entity, 0.0)
        for nid in into:
            in_win[nid] = in_win.get(nid, 0.0) + spent / len(into)
    arrive = parts[parts.event == "arrive"]
    info = {r.entity: r.attrs for r in arrive.itertuples()}
    born = {r.entity: r.attrs.get("born", r.t) for r in arrive.itertuples()}
    support = {p for p, a in info.items() if "bin" in a or "supply" in a}  # scrap bins, consumable deliveries
    exits = parts[(parts.event == "exit") & (parts.t >= W) & ~parts.entity.isin(support)]
    wip_rate = sc.run.wip_cost_hour / 60
    prods: dict = {}
    orders: dict = {}
    for r in exits.itertuples():
        acts = cost.get(r.entity, {})
        hold = (r.t - born.get(r.entity, r.t)) * wip_rate
        for key, acc in ((info.get(r.entity, {}).get("product"), prods), (r.attrs.get("order"), orders)):
            if key is None:
                continue
            g = acc.setdefault(key, {"units": 0, "activities": dict.fromkeys(ABC_ACTIVITIES, 0.0), "wait": 0.0})
            g["units"] += 1
            g["wait"] += hold
            for act, c in acts.items():
                g["activities"][act] += c
    for acc in (prods, orders):
        for g in acc.values():
            n = g["units"]
            g["cost"] = sum(g["activities"].values())
            g["unit_cost"] = g["cost"] / n
            g["unit_activities"] = {k: v / n for k, v in g["activities"].items()}
            g["unit_wait"] = g["wait"] / n
    done = set(exits.entity)
    base = out["cost"]["total"] - out["cost"]["wip_holding"]
    fin = sum(v for p, v in in_win.items() if p in done)
    sup = sum(v for p, v in in_win.items() if p in support)
    unf = sum(in_win.values()) - fin - sup
    return {"products": dict(sorted(prods.items())), "orders": dict(sorted(orders.items())),
            "finished": fin, "unfinished": unf, "support": sup, "unallocated": base - fin - unf - sup,
            "average_per_part": out["cost"]["per_part"]}


def _supplies(sc, df: pd.DataFrame, parts: pd.DataFrame, starved: pd.DataFrame, W: float, H: float) -> dict:
    """Per consumable at a machine: deliveries (tasks) made and by which vehicle, amount used, time the
    machine waited for it (stock-out) and how often, order-to-delivery time, stock at the end."""
    out: dict = {}
    st = df[(df.etype == "machine") & (df.event == "start")]
    span = max(H - W, 1e-9)
    for su in sc.supplies:
        def mine(a, su=su):
            return a.get("supply") == su.machine and a.get("product") == su.item
        arr = parts[(parts.event == "arrive") & parts["attrs"].apply(mine)]
        got = parts[(parts.event == "consume") & parts["attrs"].apply(mine)]
        ids = set(arr.entity)
        picks = parts[(parts.event == "pickup") & parts.entity.isin(ids) & (parts.t >= W)]
        by_mover: dict = {}
        for a in picks["attrs"]:
            pool = str(a.get("mover", "")).rsplit("-", 1)[0]
            by_mover[pool] = by_mover.get(pool, 0) + 1
        use = st[st.entity == su.machine]["attrs"].apply(lambda a, i=su.item: a.get("use", {}).get(i, 0.0))
        used_all = float(use.sum())
        used = float(use[st[st.entity == su.machine].t >= W].sum())
        wait = starved[(starved.entity == su.machine) & starved["attrs"].apply(lambda a, i=su.item: a.get("item") == i)]
        stock_out = float((wait.t + wait.dur).clip(upper=H).sub(wait.t.clip(lower=W)).clip(lower=0).sum())
        lead = (got.set_index("entity").t - arr.set_index("entity").t).dropna()
        out[f"{su.item}@{su.machine}"] = {
            "item": su.item, "machine": su.machine, "ordered": int((arr.t >= W).sum()),
            "deliveries": int((got.t >= W).sum()), "by_mover": by_mover, "used": used,
            "used_per_hour": used / span * 60, "stock_out_min": stock_out, "stock_out_share": stock_out / span,
            "stock_outs": int(((wait.t + wait.dur) > W).sum()), "lead_mean": float(lead.mean()) if len(lead) else None,
            "stock_end": su.start_stock + su.unit_qty * len(got) - used_all}
    return out


def _add(acc: dict, amounts: dict, sign: float = 1.0) -> None:
    for k, v in amounts.items():
        acc[k] = acc.get(k, 0.0) + sign * v


def _amounts(df: pd.DataFrame, parts: pd.DataFrame, W: float, H: float) -> dict:
    """Output and scrap in product attributes (kg, m ...), scrap bins, and the amount balance of the
    whole run: made = out + scrap + still in the system (diff ~ 0). Full scrap bins (arrive attrs.bin)
    are scrap, not new material: they are counted in `bins` / `recycled`, not in made / out / wip."""
    arr = parts[parts.event == "arrive"]
    amt = {r.entity: r.attrs["part_attrs"] for r in arr.itertuples() if "part_attrs" in r.attrs}
    sc_ev = df[(df.etype == "machine") & (df.event == "scrap")]
    if not amt and sc_ev.empty:
        return {}
    bin_of = {r.entity: r.attrs["bin"] for r in arr.itertuples() if "bin" in r.attrs}
    made: dict = {}  # new material: every part made, less what assemblies consumed to make theirs
    for r in parts[parts.event.isin(["arrive", "consume"])].itertuples():
        if "part_attrs" in r.attrs and r.entity not in bin_of:
            _add(made, r.attrs["part_attrs"], 1.0 if r.event == "arrive" else -1.0)
    ex = parts[parts.event == "exit"]
    out_all, out_w, by_prod, recycled = {}, {}, {}, {}
    for r in ex.itertuples():
        a = r.attrs.get("part_attrs") or {}
        if r.entity in bin_of:
            _add(recycled, a)
            continue
        _add(out_all, a)
        if r.t >= W:
            _add(out_w, a)
            _add(by_prod.setdefault(r.attrs.get("product"), {}), a)
    scrap_all, scrap_w, by_mach, by_sprod, lost, rec_loss = {}, {}, {}, {}, {}, {}
    for r in sc_ev.itertuples():
        a = r.attrs["amounts"]
        pid = r.attrs.get("part")
        if pid in bin_of:  # lost while processing a bin (e.g. at the scrap processing station)
            _add(rec_loss, a)
            continue
        if r.attrs.get("setup"):
            _add(made, a)  # material spent on a setup / changeover: made and scrapped at once
        _add(scrap_all, a)
        if pid is not None:
            _add(lost.setdefault(pid, {}), a)
        if r.t >= W:
            _add(scrap_w, a)
            _add(by_mach.setdefault(r.entity, {}), a)
            _add(by_sprod.setdefault(r.attrs.get("product"), {}), a)
    gone = set(ex.entity) | set(parts[parts.event == "consume"].entity)
    wip: dict = {}
    for pid, a in amt.items():
        if pid not in gone and pid not in bin_of:
            _add(wip, a)
            _add(wip, lost.get(pid, {}), -1.0)
    span = max(H - W, 1e-9)
    names = list(dict.fromkeys([k for a in amt.values() for k in a] + [k for a in sc_ev["attrs"] for k in a["amounts"]]))
    out = {
        "attrs": names,
        "output": {k: out_w.get(k, 0.0) for k in names},
        "output_per_hour": {k: out_w.get(k, 0.0) / span * 60 for k in names},
        "output_by_product": by_prod,
        "scrap": {k: scrap_w.get(k, 0.0) for k in names},
        "scrap_by_machine": by_mach,
        "scrap_by_product": by_sprod,
        "scrap_share": {k: scrap_w.get(k, 0.0) / (out_w.get(k, 0.0) + scrap_w.get(k, 0.0))
                        if out_w.get(k, 0.0) + scrap_w.get(k, 0.0) > 0 else 0.0 for k in names},
        "balance": {k: {"made": made.get(k, 0.0), "out": out_all.get(k, 0.0), "scrap": scrap_all.get(k, 0.0),
                        "wip": wip.get(k, 0.0),
                        "diff": made.get(k, 0.0) - out_all.get(k, 0.0) - scrap_all.get(k, 0.0) - wip.get(k, 0.0)}
                    for k in names},
    }
    if bin_of:
        out["bins"] = _bins(arr, bin_of, sc_ev, ex, W, span)
        out["recycled"] = {k: recycled.get(k, 0.0) for k in names}
        out["recycle_loss"] = {k: rec_loss.get(k, 0.0) for k in names}
    return out


def _bins(arr: pd.DataFrame, bin_of: dict, sc_ev: pd.DataFrame, ex: pd.DataFrame, W: float, span: float) -> dict:
    """Per machine with a scrap bin: full bins made (after warm-up) and per hour, bins recycled (left at
    their exit), the scrap still in the bin at the end (all scrap less the full bins)."""
    out: dict = {}
    full = arr[arr.entity.isin(bin_of)]
    for r in full.itertuples():
        v = out.setdefault(r.attrs["bin"], {"bins": 0, "bins_per_hour": 0.0, "recycled": 0, "in_bin_end": {}})
        _add(v["in_bin_end"], r.attrs.get("part_attrs", {}), -1.0)
        if r.t >= W:
            v["bins"] += 1
            v["bins_per_hour"] += 60 / span
    done = set(ex.entity)
    for pid, m in bin_of.items():
        out[m]["recycled"] += pid in done
    for r in sc_ev.itertuples():
        if r.entity in out and r.attrs.get("part") not in bin_of:
            _add(out[r.entity]["in_bin_end"], r.attrs["amounts"])
    for v in out.values():
        v["in_bin_end"] = {k: max(x, 0.0) for k, x in v["in_bin_end"].items()}
    return out


def _off_intervals(df: pd.DataFrame, H: float) -> dict[str, list[tuple[float, float, str]]]:
    """Entity -> [(off, on, reason)] from the calendar events; an open off ends at H."""
    ev = df[df.event.isin(["off", "on"])].sort_values("t", kind="stable")
    out: dict[str, list] = {}
    start: dict[str, tuple[float, str]] = {}
    for r in ev.itertuples():
        if r.event == "off":
            start[r.entity] = (r.t, r.attrs.get("reason", ""))
        elif r.entity in start:
            t0, why = start.pop(r.entity)
            out.setdefault(r.entity, []).append((t0, r.t, why))
    for ent, (t0, why) in start.items():
        out.setdefault(ent, []).append((t0, H, why))
    return out


def _clip_sum(iv, W: float, H: float) -> float:
    return sum(max(0.0, min(b, H) - max(a, W)) for a, b, *_ in iv)


def _add_availability(tr: dict, off: dict, W: float, H: float) -> None:
    """Available share (not off) and busy share of the available time for movers and people."""
    span = max(H - W, 1e-9)
    for who, v in tr["movers"].items():
        av = 1 - _clip_sum(off.get(who, []), W, H) / span
        busy = v["loaded_share"] + v["empty_share"]
        v["available_share"] = av
        v["busy_of_available"] = busy / av if av > 1e-9 else 0.0
        v["idle_share"] = max(0.0, v["idle_share"] - (1 - av))  # time off is not idle
    for who, v in tr.get("people", {}).items():
        av = 1 - _clip_sum(off.get(who, []), W, H) / span
        v["available_share"] = av
        v["busy_of_available"] = v["busy_share"] / av if av > 1e-9 else 0.0


def _breaks(sc, df: pd.DataFrame, parts: pd.DataFrame, off: dict, W: float, H: float) -> dict:
    """Per calendar with breaks: break windows (breaks of its members merged), the parts waiting
    to be moved (on piles) and waiting at machines at the window start / end and their maximum inside,
    and the recovery time after the window until the backlog is back to its start level."""
    members: dict[str, list[str]] = {}
    for p in sc.workers:
        if p.calendar:
            members.setdefault(p.calendar, []).extend(f"{p.id}-{k + 1}" for k in range(p.count))
    for p in sc.movers:
        if p.calendar:
            members.setdefault(p.calendar, []).extend(f"{p.id}-{k + 1}" for k in range(p.count))
    for m in sc.machines:
        if m.calendar:
            members.setdefault(m.calendar, []).append(m.id)
    pile = _steps_of(parts, "pile_in", "pickup")
    q = parts[parts.event.isin(["queue", "start"])]
    qd = {}
    for r in q.itertuples():
        key = (r.entity, r.loc)
        if r.event == "queue":
            qd[key] = r.t
    qsteps = [(t, 1) for t in qd.values()]
    qsteps += [(r.t, -1) for r in q[q.event == "start"].itertuples() if (r.entity, r.loc) in qd and qd[(r.entity, r.loc)] <= r.t]
    queued = _step_fn(qsteps)
    out = {}
    for cid, ids in members.items():
        iv = sorted((a, b) for e in ids for a, b, why in off.get(e, []) if why == "break")
        wins: list[list[float]] = []
        for a, b in iv:
            if wins and a <= wins[-1][1] + 1e-9:
                wins[-1][1] = max(wins[-1][1], b)
            else:
                wins.append([a, b])
        wins = [w for w in wins if w[0] >= W and w[1] <= H]
        if not wins:
            continue
        rec = {}
        for name, fn in (("to_move", pile), ("queued", queued)):
            st = [fn(a) for a, _ in wins]
            en = [fn(b) for _, b in wins]
            mx = [max([fn(a)] + [n for t, n in fn.points if a <= t <= b]) for a, b in wins]
            rc = []
            for (a, b), s0 in zip(wins, st):
                t_ok = next((t for t, n in fn.points if t >= b and n <= s0), None)
                rc.append(0.0 if fn(b) <= s0 else (t_ok - b if t_ok is not None else None))
            done = [x for x in rc if x is not None]
            rec.update({f"{name}_start_mean": sum(st) / len(st), f"{name}_end_mean": sum(en) / len(en),
                        f"{name}_max": max(mx), f"{name}_recovery_mean": sum(done) / len(done) if done else None,
                        f"{name}_recovery_max": max(done) if done else None})
        out[cid] = {"windows": len(wins), "minutes_mean": sum(b - a for a, b in wins) / len(wins), **rec}
    return out


class _StepFn:
    """Right-continuous step function from (t, delta) pairs: value at t, and its (t, value) points."""

    def __init__(self, deltas) -> None:
        self.points: list[tuple[float, int]] = []
        n = 0
        for t, d in sorted(deltas, key=lambda x: x[0]):
            n += d
            if self.points and self.points[-1][0] == t:
                self.points[-1] = (t, n)
            else:
                self.points.append((t, n))
        self._ts = [t for t, _ in self.points]

    def __call__(self, t: float) -> int:
        import bisect
        i = bisect.bisect_right(self._ts, t) - 1
        return self.points[i][1] if i >= 0 else 0


def _step_fn(deltas) -> _StepFn:
    return _StepFn(deltas)


def _steps_of(parts: pd.DataFrame, plus: str, minus: str) -> _StepFn:
    e = parts[parts.event.isin([plus, minus])]
    return _StepFn([(r.t, 1 if r.event == plus else -1) for r in e.itertuples()])


def _clip(x: pd.DataFrame, W: float, H: float) -> pd.Series:
    """Part of each [t, t + dur] interval inside [W, H]."""
    return ((x.t + x.dur).clip(upper=H) - x.t.clip(lower=W)).clip(lower=0)


def _generators(sc, df: pd.DataFrame, parts: pd.DataFrame, W: float, H: float) -> dict:
    """Per generator machine: parts made (fills finished in [W, H], also per product), blocked
    (output places full) count / minutes / share, output pick-up time (full pallet on its place ->
    pickup) mean / p95 over the parts picked up, max incl. pallets still waiting at H, changeovers
    count / minutes / share."""
    gens = [m for m in sc.machines if m.generator]
    if not gens:
        return {}
    span = max(H - W, 1e-9)
    mach = df[df.etype == "machine"]
    st, bl, co = (mach[mach.event == e] for e in ("start", "blocked", "changeover"))
    pin = parts[parts.event == "pile_in"]
    pk = parts[parts.event == "pickup"]
    out = {}
    for m in gens:
        s = st[st.entity == m.id]
        fin = s.t + s.dur
        done = s[(fin >= W) & (fin <= H + 1e-9)]
        prod = done["attrs"].apply(lambda a: a.get("product"))
        b = _clip(bl[bl.entity == m.id], W, H)
        c = co[co.entity == m.id]
        cc = _clip(c, W, H)
        t_in = pin[pin["loc"] == m.id].groupby("entity").t.first()
        t_out = pk[pk["loc"] == m.id].groupby("entity").t.first()
        w = (t_out - t_in.reindex(t_out.index)).dropna()
        w = w[t_out.reindex(w.index) >= W]
        still = H - t_in[~t_in.index.isin(t_out.index)]
        out[m.id] = {"made": len(done),
                     "made_by_product": {str(k): int(v) for k, v in prod.value_counts().sort_index().items()},
                     "output_slots": m.output_slots,
                     "blocked_n": int((b > 0).sum()), "blocked_min": float(b.sum()), "blocked_share": float(b.sum() / span),
                     "picked": len(w),
                     "pickup_mean": float(w.mean()) if len(w) else None,
                     "pickup_p95": float(w.quantile(0.95)) if len(w) else None,
                     "pickup_max": float(max(w.max() if len(w) else 0.0, still.max() if len(still) else 0.0))
                     if len(w) or len(still) else None,
                     "on_output_end": len(still),
                     "changeovers": int(((c.t >= W) & (c.t < H)).sum()), "changeover_min": float(cc.sum()),
                     "changeover_share": float(cc.sum() / span)}
    return out


def _transport(sc, df: pd.DataFrame, parts: pd.DataFrame, W: float, H: float) -> dict:
    """Transport time per leg (part-minutes on the way), waiting for the batch and for a mover,
    and mover utilisation (loaded / empty / idle)."""
    span = max(H - W, 1e-9)
    mv = parts[(parts.event == "move") & (parts.t >= W)]
    leg = mv["attrs"].apply(lambda a: a.get("leg"))
    # time on the way incl. load / unload of the trip the part rode on
    mv = mv.assign(_leg=leg, _tt=mv.dur + mv["attrs"].apply(lambda a: a.get("handling", 0.0)))[leg.notna()]
    legs: dict = {}
    for name, g in mv.groupby("_leg"):
        per_part = g.groupby("entity")._tt.sum()
        legs[name] = {"parts": int(len(per_part)), "mean_min": float(per_part.mean()), "total_min": float(g._tt.sum()),
                      "wait_batch_mean": None, "wait_mover_mean": None, "trips": 0}
    # waits: pair every pickup with the part's preceding pile_in
    ev = parts[parts.event.isin(["pile_in", "pickup"])].sort_values(["entity", "t"], kind="stable")
    waits: dict[str, list] = {}
    last_in: dict[str, float] = {}
    for r in ev.itertuples():
        if r.event == "pile_in":
            last_in[r.entity] = r.t
        elif r.entity in last_in and r.t >= W:
            ready = r.attrs.get("ready", r.t)
            waits.setdefault(r.attrs.get("leg"), []).append((ready - last_in.pop(r.entity), r.t - ready))
    for name, w in waits.items():
        d = legs.setdefault(name, {"parts": 0, "mean_min": 0.0, "total_min": 0.0})
        d["wait_batch_mean"] = sum(a for a, _ in w) / len(w)
        d["wait_mover_mean"] = sum(b for _, b in w) / len(w)
        d["wait_mover_p95"] = float(pd.Series([b for _, b in w]).quantile(0.95))  # criteria
        d["wait_mover_max"] = max(b for _, b in w)
    # movers
    movers: dict = {}
    m = df[(df.etype == "mover") & (df.event == "move")]
    nod = df[(df.etype == "mover") & (df.event == "no_driver")]
    w = df[df.etype == "worker"]
    walk_to = w[(w.event == "move") & w["attrs"].apply(lambda a: a.get("role") == "driver")]
    walk_to = walk_to.assign(_to=walk_to["attrs"].apply(lambda a: a.get("to")))
    names = [f"{p.id}-{k + 1}" for p in sc.movers for k in range(p.count)]
    names += sorted(set(m.entity) - set(names))
    for who in names:
        g = m[m.entity == who]
        loaded = g["attrs"].apply(lambda a: a.get("load", 0) > 0)
        clip = ((g.t + g.dur).clip(upper=H) - g.t.clip(lower=W)).clip(lower=0)
        hand = g["attrs"].apply(lambda a: a.get("handling", 0.0))[loaded & (g.t >= W)].sum()
        busy_l, busy_e = float(clip[loaded].sum() + hand), float(clip[~loaded].sum())
        # waiting for a driver: stood free while a task waited and no driver was free, or its driver walked over
        no_drv = float(_clip(nod[nod.entity == who], W, H).sum() + _clip(walk_to[walk_to._to == who], W, H).sum())
        role = next((p.kind for p in sc.movers if who.startswith(p.id + "-")), "operator")
        movers[who] = {"role": role, "trips": int((loaded & (g.t >= W)).sum()),
                       "loaded_share": busy_l / span, "empty_share": busy_e / span,
                       "driver_wait_share": no_drv / span,
                       "idle_share": max(0.0, 1 - (busy_l + busy_e + no_drv) / span),
                       "loaded_m": float(g[loaded & (g.t >= W)]["attrs"].apply(lambda a: a["dist"]).sum()),
                       "empty_m": float(g[~loaded & (g.t >= W)]["attrs"].apply(lambda a: a["dist"]).sum())}
    # trips per leg (vehicle / operator trips: loaded mover moves)
    lm = m[(m.t >= W) & m["attrs"].apply(lambda a: a.get("load", 0) > 0)]
    for name, n in lm["attrs"].apply(lambda a: a.get("leg")).value_counts().items():
        if name in legs:
            legs[name]["trips"] = int(n)
    total = float(mv._tt.sum())
    moved = int(mv.entity.nunique())
    return {"total_min": total, "per_part_mean": total / moved if moved else None, "legs": legs, "movers": movers,
            "tasks": _tasks(df, W), "people": _people(sc, df, W, H)}


def _tasks(df: pd.DataFrame, W: float) -> dict:
    """Task queue: wait from task ready to vehicle assigned, per priority: count, mean, p95, max."""
    tw = df[(df.event == "task_wait") & (df.t >= W)]
    if tw.empty:
        return {}
    pr = tw["attrs"].apply(lambda a: a.get("priority", 0))
    out = {}
    for p, g in tw.groupby(pr):
        out[int(p)] = {"tasks": len(g), "wait_mean": float(g.dur.mean()), "wait_p95": float(g.dur.quantile(0.95)),
                       "wait_max": float(g.dur.max())}
    return dict(sorted(out.items(), reverse=True))


def _people(sc, df: pd.DataFrame, W: float, H: float) -> dict:
    """Per worker: share of time at operations (walk + process), walking to vehicles and driving,
    busy share (their sum) and trips driven."""
    span = max(H - W, 1e-9)
    ids = [f"{p.id}-{k + 1}" for p in sc.workers for k in range(p.count)]
    if not ids:
        return {}
    w = df[df.etype == "worker"]
    mv = w[w.event == "move"]
    drv_walk = mv["attrs"].apply(lambda a: a.get("role") == "driver")
    dr = w[w.event == "drive"]
    st = df[(df.etype == "machine") & (df.event == "start")]
    who = st["attrs"].apply(lambda a: a.get("worker"))
    out = {}
    for wid in ids:
        ops = float(_clip(st[who == wid], W, H).sum() + _clip(mv[(mv.entity == wid) & ~drv_walk], W, H).sum())
        walk = float(_clip(mv[(mv.entity == wid) & drv_walk], W, H).sum())
        drive = float(_clip(dr[dr.entity == wid], W, H).sum())
        out[wid] = {"ops_share": ops / span, "walk_to_vehicle_share": walk / span, "drive_share": drive / span,
                    "busy_share": (ops + walk + drive) / span, "trips": int((dr[dr.entity == wid].t >= W).sum())}
    return out


def _assembly(sc, parts: pd.DataFrame, W: float) -> dict:
    """Per assembled product: kits done, parts made, and per component the parts used,
    mean wait in the kit lane and how often it was the *limiting* (last-arriving) component."""
    out: dict = {}
    asm = [p for p in sc.products if p.assembled]
    if not asm:
        return out
    kit_in = parts[parts.event == "kit_in"].groupby("entity").t.last()
    cons = parts[(parts.event == "consume") & (parts.t >= W)]
    born = parts[(parts.event == "arrive") & (parts["loc"] != "source") & (parts.t >= W)]
    for p in asm:
        made = int(sum(a.get("product") == p.id for a in born["attrs"]))
        c = cons[cons["attrs"].apply(lambda a, pid=p.id: a.get("kit") == pid)]
        comps = {k: {"qty": q, "used": 0, "wait_mean": None, "limiting": 0} for k, q in p.components.items()}
        if len(c):
            prod = c["attrs"].apply(lambda a: a.get("product"))
            wait = c["attrs"].apply(lambda a: a.get("wait", 0.0))
            for k in comps:
                sel = prod == k
                comps[k]["used"] = int(sel.sum())
                comps[k]["wait_mean"] = float(wait[sel].mean()) if sel.any() else None
            kit_id = c["attrs"].apply(lambda a: a.get("into", [""])[0])
            for _, g in c.assign(_kit=kit_id, _prod=prod).groupby("_kit"):
                tin = kit_in.reindex(g.entity)
                if tin.notna().any():
                    last = g._prod.iloc[int(tin.values.argmax())]
                    comps[last]["limiting"] += 1
        kits = (int(born[born["attrs"].apply(lambda a, pid=p.id: a.get("product") == pid)]["attrs"].apply(
            lambda a: a["from"][0] if a.get("from") else "").nunique()) if p.split else made // max(p.output_qty, 1))
        out[p.id] = {"kits": kits, "made": made, "output_qty": p.output_qty, "components": comps}
    return out


def _walk(steps: list[tuple[float, int]], W: float, H: float):
    """Yield (t0, t1, level) pieces of a step function restricted to [W, H]."""
    n, last = 0, W
    for t, d in sorted(steps, key=lambda x: x[0]):
        t = min(max(t, W), H)
        if t > last:
            yield last, t, n
            last = t
        n += d
    if H > last:
        yield last, H, n


def _time_avg(steps, W, H) -> tuple[float, int]:
    span = max(H - W, 1e-9)
    area, mx = 0.0, 0
    for t0, t1, n in _walk(steps, W, H):
        area += (t1 - t0) * n
        mx = max(mx, n)
    return float(area / span), int(mx)


def _time_quantile(steps, q: float, W, H) -> int:
    """Smallest level that the step function stays at or below for a share q of [W, H]."""
    span = max(H - W, 1e-9)
    share: dict[int, float] = {}
    for t0, t1, n in _walk(steps, W, H):
        share[n] = share.get(n, 0.0) + (t1 - t0) / span
    acc = 0.0
    for n in sorted(share):
        acc += share[n]
        if acc >= q - 1e-9:
            return int(n)
    return int(max(share, default=0))


def _area_places(a, g: pd.DataFrame, W: float, H: float) -> dict:
    """Floor m², m² per pallet (capacity), time share each floor place holds >= 1 pallet (mean / max over
    places) and mean pallets per floor place on each level (level use)."""
    floor = a.floor_places()
    n_floor = len(floor)
    occ: dict[tuple, list] = {}
    for r in g.itertuples():
        at = r.attrs or {}
        if "lane" not in at:
            continue
        key = (at["lane"], at["pos"], at.get("level", 1))
        occ.setdefault(key, []).append((r.t, 1 if r.event == "area_in" else -1))
    span = max(H - W, 1e-9)
    per_place: dict[tuple, list] = {}
    for (lane, pos, lvl), st in occ.items():
        per_place.setdefault((lane, pos), []).extend(st)
    use = [min(1.0, sum(t1 - t0 for t0, t1, n in _walk(st, W, H) if n >= 1) / span) for st in per_place.values()]
    use += [0.0] * max(0, n_floor - len(use))
    levels = {}
    for lvl in range(1, a.levels + 1):
        st = [x for (_, _, lv), s in occ.items() if lv == lvl for x in s]
        levels[lvl] = _time_avg(st, W, H)[0] / n_floor if n_floor else 0.0
    m2 = a.floor_m2()
    return {"m2": m2, "floor_places": n_floor, "levels": a.levels, "m2_per_pallet": m2 / max(a.size(), 1),
            "place_use_mean": sum(use) / len(use) if use else 0.0, "place_use_max": max(use, default=0.0),
            "level_use": levels}


def _area_rules(a, g: pd.DataFrame, lane_ev: pd.DataFrame, W: float, H: float) -> dict:
    """Dwell and lane KPIs of one WIP area.

    in_rate = parts entering per minute and stay_mean = mean minutes on the place (Little: mean ≈ in_rate x
    stay_mean); age at pick (attrs.age = minutes since the part was made) mean / max, early_picks = parts that
    left younger than min_dwell (0 by construction), ready_wait = age - min_dwell (time a ready part still
    waited); mixed_lanes = lanes that ever held two keys at once (key = lane_key, product when none);
    lane_fill_mean = mean share of a lane's places taken; locked_share = mean share of time a lane was
    closed to new parts (full / timeout until empty)."""
    span = max(H - W, 1e-9)
    ins = g[g.event == "area_in"]
    outs = g[(g.event == "area_out") & (g.t >= W)]
    stays, last_in = [], {}
    for r in g.itertuples():
        if r.event == "area_in":
            last_in[r.entity] = r.t
        elif r.entity in last_in:
            t0 = last_in.pop(r.entity)
            if t0 >= W:
                stays.append(r.t - t0)
    ages = [at["age"] for at in outs["attrs"] if "age" in at]
    all_ages = [at["age"] for at in g[g.event == "area_out"]["attrs"] if "age" in at]
    wait = [x - a.min_dwell for x in ages] if a.min_dwell > 0 else []
    # lanes: occupancy and keys present
    key_of = {"product": lambda at: at.get("product"), "origin": lambda at: at.get("origin"),
              "origin+product": lambda at: (at.get("origin"), at.get("product"))}.get(a.lane_key, lambda at: at.get("product"))
    lane_cap: dict[int, int] = {}
    for p in a.places():
        lane_cap[p.lane] = lane_cap.get(p.lane, 0) + 1
    lane_steps: dict[int, list] = {}
    keys_in: dict[int, dict] = {}
    key_by_part: dict[str, object] = {}
    mixed: set[int] = set()
    for r in g.itertuples():
        at = r.attrs or {}
        if "lane" not in at:
            continue
        ln = at["lane"]
        lane_steps.setdefault(ln, []).append((r.t, 1 if r.event == "area_in" else -1))
        ks = keys_in.setdefault(ln, {})
        if r.event == "area_in":
            k = key_by_part[r.entity] = key_of(at)
            ks[k] = ks.get(k, 0) + 1
            if sum(1 for v in ks.values() if v > 0) > 1:
                mixed.add(ln)
        else:
            k = key_by_part.pop(r.entity, None)
            if k in ks:
                ks[k] -= 1
    fill = [_time_avg(lane_steps.get(ln, []), W, H)[0] / c for ln, c in lane_cap.items() if c]
    locked = []
    closes: dict[int, list] = {}
    for r in lane_ev[lane_ev.event == "lane_close"].itertuples():
        closes.setdefault(r.attrs["lane"], []).append((r.t, 1 if r.attrs.get("why") in ("full", "timeout") else -1))
    for ln in lane_cap:
        st = [(t, d) for t, d in closes.get(ln, [])]
        n, fixed = 0, []
        for t, d in st:  # an empty lane that was never closed (why = empty while open) must not go below 0
            if d < 0 and n == 0:
                continue
            n += d
            fixed.append((t, d))
        locked.append(_time_at_least(fixed, 1, W, H))
    return {"in_rate": len(ins[ins.t >= W]) / span, "stay_mean": sum(stays) / len(stays) if stays else None,
            "age_mean": sum(ages) / len(ages) if ages else None, "age_max": max(ages, default=None),
            "early_picks": sum(1 for x in all_ages if x < a.min_dwell - 1e-9),
            "ready_wait_mean": sum(wait) / len(wait) if wait else None, "ready_wait_max": max(wait, default=None),
            "mixed_lanes": len(mixed), "lane_fill_mean": sum(fill) / len(fill) if fill else 0.0,
            "locked_share": sum(locked) / len(locked) if locked else 0.0}


def _time_at_least(steps, level: int, W, H) -> float:
    span = max(H - W, 1e-9)
    return float(sum(t1 - t0 for t0, t1, n in _walk(steps, W, H) if n >= level) / span)


def waiting_times(res: SimResult) -> pd.Series:
    """Queue waiting time per (part, station) visit = start - queue."""
    df = res.log.to_frame()
    p = df[df.etype == "part"]
    q = p[p.event == "queue"].groupby(["entity", "loc"]).t.first()
    s = p[p.event == "start"].groupby(["entity", "loc"]).t.first()
    return (s - q).dropna()


_T95 = {1: 12.71, 2: 4.30, 3: 3.18, 4: 2.78, 5: 2.57, 6: 2.45, 7: 2.36, 8: 2.31, 9: 2.26,
        10: 2.23, 15: 2.13, 20: 2.09, 30: 2.04}


def _t95(df: int) -> float:
    keys = [k for k in _T95 if k <= df]
    return _T95[max(keys)] if keys else 1.96


def replicate(sc, reps: int, progress=None, first: dict | None = None) -> dict[str, tuple[float, float]]:
    """Run `reps` seeds; return {kpi: (mean, 95% CI half-width)} for scalar KPIs.

    `first` = KPIs of the run with the base seed when already computed (skips that run);
    `progress(done_fraction)` is called before each run and may raise to cancel."""
    from factsimod.engine.core import simulate

    rows = []
    for r in range(reps):
        if progress is not None:
            progress(r / reps)
        rows.append(first if r == 0 and first is not None else kpis(simulate(sc, seed=sc.run.seed + r)))
    return summarize_runs(rows)


def summarize_runs(rows: list[dict]) -> dict[str, tuple[float, float]]:
    """Mean and 95% CI half-width of the scalar KPIs of several runs."""
    out = {}
    extra: list[str] = []
    for r in rows:
        r["transport_min"] = r["transport"]["total_min"]
        for k, v in (r.get("amounts") or {}).get("output", {}).items():  # output per attribute
            r[f"output_{k}"] = v
            extra.append(f"output_{k}")
    for key in ("throughput", "throughput_per_hour", "cycle_time_mean", "wip_end", "wip_mean", "transport_min",
                *dict.fromkeys(extra)):
        s = pd.Series([r.get(key) for r in rows], dtype=float).dropna()
        if len(s) == 0:
            continue
        half = _t95(len(s) - 1) * s.std() / len(s) ** 0.5 if len(s) > 1 else 0.0
        out[key] = (float(s.mean()), float(half))
    return out
