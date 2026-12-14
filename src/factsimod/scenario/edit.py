"""Editing operations that keep a scenario consistent: renames that update every reference,
deletes that clean up after themselves, and unique ids. Used by the UI, tested on their own.
All functions change the scenario in place; the caller validates afterwards."""
from __future__ import annotations

import re

from factsimod.scenario.models import Scenario


def next_id(base: str, taken) -> str:
    """'CUT-1' -> 'CUT-2' (or the next free number); 'PACK' -> 'PACK-2'."""
    taken = set(taken)
    m = re.match(r"^(.*?)(?:-(\d+))?$", base)
    stem, n = m.group(1) or base, int(m.group(2) or 1)
    while True:
        n += 1
        cand = f"{stem}-{n}"
        if cand not in taken:
            return cand


def rename_machine(sc: Scenario, old: str, new: str) -> None:
    for m in sc.machines:
        if m.id == old:
            m.id = new
    for a in sc.layout.wip_areas:
        a.machines = [new if x == old else x for x in a.machines]
    for c in sc.layout.conveyors:
        c.start = new if c.start == old else c.start
        c.end = new if c.end == old else c.end
    for r in sc.transport:
        r.start = new if r.start == old else r.start
    for su in sc.supplies:
        su.machine = new if su.machine == old else su.machine
    for p in sc.products:
        p.sink = new if p.sink == old else p.sink


def rename_type(sc: Scenario, old: str, new: str) -> None:
    for t in sc.machine_types:
        if t.id == old:
            t.id = new
    for m in sc.machines:
        if m.type == old:
            m.type = new
    for p in sc.products:
        for op in p.routing:
            if op.machine_type == old:
                op.machine_type = new
    for r in sc.transport:
        r.start = new if r.start == old else r.start
        r.end = new if r.end == old else r.end


def rename_product(sc: Scenario, old: str, new: str) -> None:
    for p in sc.products:
        if p.id == old:
            p.id = new
        if old in p.components:
            p.components = {(new if k == old else k): v for k, v in p.components.items()}
    for a in sc.arrivals:
        if a.product == old:
            a.product = new
    for m in sc.machines:
        if old in m.process_time:
            m.process_time = {(new if k == old else k): v for k, v in m.process_time.items()}
        for it in m.campaign:
            it.product = new if it.product == old else it.product
        m.scrap_product = new if m.scrap_product == old else m.scrap_product


def rename_mover(sc: Scenario, old: str, new: str) -> None:
    for mp in sc.movers:
        if mp.id == old:
            mp.id = new
    for r in sc.transport:
        if old in r.movers:
            r.movers = {(new if k == old else k): v for k, v in r.movers.items()}


def rename_skill(sc: Scenario, old: str, new: str) -> None:
    """Change a worker skill everywhere (pools incl. extra skills, routing steps, vehicle driver skills)."""
    for w in sc.workers:
        w.skills = [new if x == old else x for x in w.skills]
    for mp in sc.movers:
        if mp.driver_skill == old:
            mp.driver_skill = new
    for w in sc.workers:
        if w.skill == old:
            w.skill = new
    for p in sc.products:
        for op in p.routing:
            if op.skill == old:
                op.skill = new


def delete_product(sc: Scenario, pid: str) -> None:
    """Remove a product with its arrivals and per-product machine times; it also leaves any BOM."""
    sc.products = [p for p in sc.products if p.id != pid]
    sc.arrivals = [a for a in sc.arrivals if a.product != pid]
    for p in sc.products:
        p.components.pop(pid, None)
    for m in sc.machines:
        m.process_time.pop(pid, None)
        if m.scrap_product == pid:  # the bin has nothing to become
            m.scrap_bin = m.scrap_product = None


def duplicate_product(sc: Scenario, pid: str) -> str:
    """Copy a product (routing, BOM, amounts, cost) with its arrival streams and per-product machine
    times under a new id; returns the id. The copy is not put into any assembly or order."""
    src = next(p for p in sc.products if p.id == pid)
    new = next_id(pid, [p.id for p in sc.products])
    sc.products.insert(sc.products.index(src) + 1, src.model_copy(deep=True, update={"id": new}))
    sc.arrivals += [a.model_copy(deep=True, update={"product": new, "order": None, "due": None})
                    for a in sc.arrivals if a.product == pid]  # a copy does not join the original's orders
    for m in sc.machines:
        if pid in m.process_time:
            m.process_time[new] = m.process_time[pid].model_copy()
    return new


def type_usage(sc: Scenario, type_id: str) -> tuple[int, int]:
    """(machines of this type, routing steps that need it)."""
    return (sum(m.type == type_id for m in sc.machines),
            sum(op.machine_type == type_id for p in sc.products for op in p.routing))


def flow(sc: Scenario, pid: str) -> list[str]:
    """Stations a product passes, for the routing diagram: SOURCE / kit, steps, SINK or its assembly."""
    p = next(p for p in sc.products if p.id == pid)
    steps = [op.machine_type for op in p.routing]
    head = ["kit " + " + ".join(f"{q}×{c}" for c, q in p.components.items())] if p.assembled else ["SOURCE"]
    par = sc.parent_of(pid)
    tail = [f"→ {par.id} ({par.routing[0].machine_type})"] if par else ["SINK"]
    return head + steps + tail


def free_id(stem: str, taken) -> str:
    """First free 'stem-1', 'stem-2', ..."""
    taken = set(taken)
    n = 1
    while f"{stem}-{n}" in taken:
        n += 1
    return f"{stem}-{n}"
