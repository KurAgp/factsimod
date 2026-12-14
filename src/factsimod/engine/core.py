"""DES engine (SimPy).

Flow of a part: arrive at source -> for each operation in its routing:
  move to the chosen machine -> queue -> (call worker if skill needed;
  worker walks to machine) -> process -> release -> next operation
-> move to sink -> exit.

Machine choice: among machines of the required type, the one with the
fewest parts waiting + in process (ties: shortest travel distance).

Breakdowns: a failure waits for the running job to finish (non-preemptive),
then takes every slot of the machine for the repair time and logs down/up.

WIP areas: a part heading to a machine that has a WIP area reserves a slot there first
(the upstream machine blocks while the area is full), parks on the slot, and walks to the
machine only once the machine is free. A ruled area (min dwell / pick rule / lane key / levels)
gives places lane by lane and its machines pull parts by the rule (`Model.puller`): a part may
leave only once it has aged `min_dwell` since it was made (`ready`), top pallets first.

Generator machines: a `generator` takes no input. Its process (`Model.generator`) fills one
part after the other of the product its campaign (`Plan`) names, on one of its output pallet places
(`OutRes`); with every place taken it is `blocked` until a part is picked up. A campaign switch
costs the machine's `setup_time` as a `changeover` stop. The full part waits on its place (`pile_in`)
until it leaves (`pickup`: a mover, or SELF when the next station has room). Routings never send
parts to a generator; arrivals of a product only generators make are ignored.

Conveyors: a move between two stations joined by a conveyor rides the belt (belt speed,
optional belt capacity) instead of being carried along the aisle path.

Assembly (bill of materials): a product with `components` is born at its first routing step.
Each component, after its own routing, reserves a slot in its kit lane at an assembly machine
(blocking its last machine while the lane is full), travels there and waits (`kit_in`). An
assembler process per (machine, product) takes a complete kit, consumes the components
(`consume`), creates `output_qty` new parts (`arrive` at the machine) and processes them.
See docs/assembly_design.md.

Material handling (TransportRule): on a matching leg the part is put aside on the sending
station's pile (`pile_in`). When `batch` parts are there (or `max_wait` has passed) the batch
is dispatched: each part reserves its next station, one mover is drawn from the rule's mix and
carries it - SELF (parts move themselves), OPERATOR (the sending machine stops while its
operator carries and walks back, `away`) or a mover pool (handler / forklift walks empty to
the pile, loads, carries, unloads; `pickup` / `drop`). A trip ends early when the mover is
full, the destination changes or the next station has no room (no deadlock).

Vehicles and drivers: with drivers (`MoverPool.driver_skill`), transport priorities, first-free
rules or nearest dispatch, trips become *tasks* in one queue (`Model._assign`): a free vehicle with a
free driver (a worker with that skill, who may walk over from another vehicle) takes the highest-priority
task it can serve, then the oldest (fifo) or the closest one (nearest). Without those a store-based
FIFO is used. A vehicle that cannot stack puts pallets only on empty floor places; delivering to
an area with levels it drives to the place (`stack_time` per pallet put on an upper level).

Calendars: a worker, vehicle or machine with a calendar goes `off` at each scheduled break /
end of shift once it has finished the task it is on (non-preemptive) and comes back `on`; while off
(or about to go off) it takes no new task. Resources without a calendar are always available.

Rework / branching: `Operation.goto` sends a share of the parts to another routing step after this
one (back = rework, ahead = skip); the part `finish` event then carries `next` (1-based step).

Orders: an arrival stream with an `order` id starts at `start`; its parts (and the parts assembled
from them) carry `order` on arrive / exit, so due-date KPIs follow from the log.

Interrupting failures and planned maintenance: with `Machine.preempt` a failure stops the running
job at once; it resumes after the repair (its machine `start` is split, the rest logged as a `start` with
`resume`). `pm_every` / `pm_time` take the machine `off` (reason maintenance) like a calendar break.

Every move carries its obstacle-free polyline in attrs.path, so the replay never cuts walls.
"""
from __future__ import annotations

import bisect
import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field

import simpy

from factsimod.engine.eventlog import EventLog
from factsimod.layout.paths import PathService, polyline_length
from factsimod.layout.validate import RouteError, is_error, validate_routes
from factsimod.scenario.models import (
    MOVER_OPERATOR,
    MOVER_SELF,
    CampaignItem,
    Conveyor,
    Machine,
    Product,
    Scenario,
    Supply,
    TransportRule,
    WipArea,
)

MANAGED = object()  # "next leg is handled by a transport rule" marker for Model.part
FIRST_FREE = "*first_free*"  # mover "kind" of a first-free rule: any listed pool, first free vehicle


@dataclass
class SimResult:
    log: EventLog
    scenario: Scenario
    horizon: float


class MachineRes:
    def __init__(self, env: simpy.Environment, m: Machine) -> None:
        self.m = m
        self.res = simpy.PriorityResource(env, capacity=m.capacity)
        self.last_product: str | None = None
        # finite input buffer: slots are reserved by parts heading here, freed when service starts
        self.buf = simpy.Resource(env, capacity=m.queue_capacity) if m.queue_capacity else None
        self.held = 0  # parts parked in a ruled WIP area waiting to be picked by this machine
        self.fail = env.event() if m.preempt else None  # fires when the machine fails (running jobs stop)
        self.repaired: simpy.Event | None = None  # set while it is down; fires when it is repaired

    @property
    def load(self) -> int:
        return len(self.res.queue) + self.res.count + self.held

    @property
    def full(self) -> bool:
        return self.buf is not None and self.buf.count + len(self.buf.queue) >= self.buf.capacity


@dataclass
class Lane:
    """One lane of a ruled WIP area: free -> open (holds one key) -> closed (takes no more) -> free."""

    no: int
    slots: list[int] = field(default_factory=list)  # place indices in fill order
    key: str | None = None
    status: str = "free"  # free / open / closed
    next: int = 0  # lane_fifo / lane_block: next place to fill
    occ: set[int] = field(default_factory=set)  # places reserved or taken
    t_close: float = 0.0
    gen: int = 0  # bumps when the lane is freed (invalidates close timers)


@dataclass
class Parked:
    """A part standing on its place in a ruled WIP area, waiting to be picked by its machine."""

    pid: str
    tk: Ticket
    mid: str
    born: float
    seq: int
    go: simpy.Event
    ready: bool


class AreaRes:
    """A WIP area: a place-counting resource plus which physical places are free.

    A part reserves the lowest free place index (fill order) and travels to that floor place;
    the level is given when it gets there - the lowest empty level of the place - so a pallet
    is never parked on top of an empty level (the one reserved below may still be on its way).

    A *ruled* area (`WipArea.ruled`: min dwell, pick rule, lane key or levels > 1) gives places
    lane by lane per key (`reserve`) and lets each of its machines pull the next part by the
    rule (`choose`, see Model.puller) instead of serving parts in arrival order."""

    def __init__(self, env: simpy.Environment, a: WipArea, log: EventLog | None = None) -> None:
        self.env, self.a, self.log = env, a, log
        self.places = a.places()
        self.pts = [(p.x, p.y) for p in self.places]
        self.cap = len(self.pts)
        self.res = simpy.Resource(env, capacity=self.cap)
        self.free = list(range(self.cap))
        self.spot = [(p.lane, p.pos) for p in self.places]
        self.stacked: dict[tuple[int, int], set[int]] = {}  # floor place -> occupied levels
        self.ruled = a.ruled
        self.lanes: dict[int, Lane] = {}
        for i, p in enumerate(self.places):
            self.lanes.setdefault(p.lane, Lane(p.lane)).slots.append(i)
        self.used = 0  # ruled: places reserved or taken
        self.waiters: list[tuple[str, bool, simpy.Event]] = []  # ruled: (key, floor only?, event) waiting
        self.spot_use: dict[tuple[int, int], int] = {}  # floor place -> places reserved / taken on it
        self.at: dict[int, Parked] = {}  # ruled: place index -> part standing there
        self.seq = 0
        self.sig = env.event()  # ruled: fires on every change that may let a machine pick

    # --- ruled areas: places ---------------------------------------------
    def key_for(self, prod: Product | None, origin: str) -> str:
        k = self.a.lane_key
        pid = prod.id if prod is not None else ""
        return "" if k == "none" else pid if k == "product" else origin if k == "origin" else f"{origin}+{pid}"

    def _open_slot(self, s: int, floor: bool) -> bool:
        """Place index `s` may be given: free, and for a vehicle that cannot stack on an empty floor place."""
        return not floor or not self.spot_use.get(self.spot[s])

    def _lane_room(self, ln: Lane, floor: bool) -> bool:
        if self.a.pick_rule in WipArea.LANE_RULES:
            return any(self._open_slot(s, floor) for s in ln.slots[ln.next:]) if floor else ln.next < len(ln.slots)
        return any(s not in ln.occ and self._open_slot(s, floor) for s in ln.slots)

    def _lane_for(self, key: str, dry: bool = False, floor: bool = False) -> Lane | None:
        """The open lane that takes `key` next, else a free lane (opened unless `dry`). `floor`: the
        part can only go on an empty floor place (its vehicle cannot stack)."""
        for ln in self.lanes.values():
            if ln.status == "open" and ln.key == key and self._lane_room(ln, floor):
                return ln
        ln = next((ln for ln in self.lanes.values() if ln.status == "free"), None)
        if ln is not None and not dry:
            self._open(ln, key)
        return ln

    def can_take(self, key: str, floor: bool = False) -> bool:
        if any(k == key for k, _, _ in self.waiters):
            return False
        if not self.a.uses_lanes:
            return any(self._open_slot(s, floor) for s in self.free)
        return self._lane_for(key, dry=True, floor=floor) is not None

    def take(self, key: str, floor: bool = False) -> int | None:
        """Reserve a place for a part with `key` (None = no room for that key now)."""
        if not self.a.uses_lanes:
            slot = next((s for s in self.free if self._open_slot(s, floor)), None)
            if slot is None:
                return None
            self.free.remove(slot)
        else:
            ln = self._lane_for(key, floor=floor)
            if ln is None:
                return None
            if self.a.pick_rule in WipArea.LANE_RULES:
                while not self._open_slot(ln.slots[ln.next], floor):
                    ln.next += 1  # a vehicle that cannot stack skips the upper levels (they stay empty)
                slot = ln.slots[ln.next]
                ln.next += 1
            else:  # random access inside the lane
                slot = next(s for s in ln.slots if s not in ln.occ and self._open_slot(s, floor))
            ln.occ.add(slot)
            self.free.remove(slot)
            if self.a.pick_rule in WipArea.LANE_RULES and ln.next == len(ln.slots):
                self._close(ln, "full")
        self.used += 1
        sp = self.spot[slot]
        self.spot_use[sp] = self.spot_use.get(sp, 0) + 1
        return slot

    def reserve(self, key: str, floor: bool = False):
        """Wait (FIFO per key) until a place for `key` is free; returns the place index."""
        if self.can_take(key, floor):
            return self.take(key, floor)
        ev = self.env.event()
        self.waiters.append((key, floor, ev))
        slot = yield ev
        return slot

    def release(self, slot: int) -> None:
        """A part left its place (after `area_out` was logged)."""
        self.used -= 1
        self.spot_use[self.spot[slot]] -= 1
        self.free.append(slot)
        self.free.sort()
        if self.a.uses_lanes:
            ln = self.lanes[self.spot[slot][0]]
            ln.occ.discard(slot)
            if not ln.occ:
                self._lane_event(ln, "lane_close", why="empty")
                ln.status, ln.key, ln.next = "free", None, 0
                ln.gen += 1
        for key, floor, ev in list(self.waiters):
            if (slot := self.take(key, floor)) is not None:
                self.waiters.remove((key, floor, ev))
                ev.succeed(slot)
        self.changed()

    def _open(self, ln: Lane, key: str) -> None:
        ln.status, ln.key, ln.next = "open", key, 0
        self._lane_event(ln, "lane_open")
        if self.a.pick_rule == "lane_block" and self.a.lane_close_after:
            self.env.process(self._close_timer(ln, ln.gen))

    def _close_timer(self, ln: Lane, gen: int):
        yield self.env.timeout(self.a.lane_close_after)
        if ln.gen == gen and ln.status == "open":
            self._close(ln, "timeout")
            self.changed()

    def _close(self, ln: Lane, why: str) -> None:
        ln.status, ln.t_close = "closed", self.env.now
        self._lane_event(ln, "lane_close", why=why)

    def _lane_event(self, ln: Lane, event: str, **extra) -> None:
        self.log.log(t=self.env.now, entity=self.a.id, etype="area", event=event, loc=self.a.id,
                     attrs={"lane": ln.no, "key": ln.key, "parts": len(ln.occ), **extra})

    @property
    def full_ruled(self) -> bool:
        return self.used + len(self.waiters) >= self.cap

    # --- ruled areas: picking ----------------------------------------------
    def changed(self) -> None:
        if not self.sig.triggered:
            self.sig.succeed()
        self.sig = self.env.event()

    def covered(self, e: Parked) -> bool:
        """Another pallet stands on top of this one."""
        return max(self.stacked.get(self.spot[e.tk.slot], {0})) > e.tk.level

    def holds(self, mid: str) -> bool:
        return any(e.mid == mid for e in self.at.values())

    def choose(self, mid: str) -> Parked | None:
        """The part machine `mid` may take now by the area's pick rule (None = nothing ready)."""
        rule = self.a.pick_rule
        if rule == "fifo":
            top = [e for e in self.at.values() if e.mid == mid and not self.covered(e)]
            e = min(top, key=lambda e: e.seq, default=None)
            return e if e is not None and e.ready else None
        if rule == "oldest_ready":
            return min((e for e in self.at.values() if e.mid == mid and e.ready and not self.covered(e)),
                       key=lambda e: (e.born, e.seq), default=None)
        if rule == "lane_fifo":  # the head of each lane (top pallet of its first place)
            best = None
            for ln in self.lanes.values():
                if not ln.occ:
                    continue
                head = min(self.spot[s][1] for s in ln.occ)
                for s in ln.occ:
                    e = self.at.get(s)
                    if (e is not None and self.spot[s][1] == head and e.mid == mid and e.ready and not self.covered(e)
                            and (best is None or (e.born, e.seq) < (best.born, best.seq))):
                        best = e
            return best
        # lane_block: a closed lane whose parts are all there and ready is emptied from its open end
        for ln in sorted((ln for ln in self.lanes.values() if ln.status == "closed" and ln.occ),
                         key=lambda ln: (ln.t_close, ln.no)):
            if not all(s in self.at and self.at[s].ready for s in ln.occ):
                continue
            e = max((self.at[s] for s in ln.occ if not self.covered(self.at[s])),
                    key=lambda e: (self.spot[e.tk.slot][1], e.tk.level, e.seq))
            if e.mid == mid:
                return e
        return None

    def park(self, slot: int) -> int:
        """The part reserved on `slot` arrives: take the lowest empty level of its place."""
        used = self.stacked.setdefault(self.spot[slot], set())
        lvl = next(k for k in range(1, self.a.levels + 1) if k not in used)
        used.add(lvl)
        return lvl

    def leave(self, slot: int, level: int) -> None:
        self.stacked[self.spot[slot]].discard(level)

    def where(self, slot: int, level: int) -> dict:
        lane, pos = self.spot[slot]
        return {"level": level, "lane": lane, "pos": pos}

    @property
    def full(self) -> bool:
        if self.ruled:
            return self.full_ruled
        return self.res.count + len(self.res.queue) >= self.res.capacity


class Plan:
    """A generator's campaign: which product to fill now. Items with a `duration` end on the plan
    clock (start_offset + durations, no drift); items with a `count` end with their last part."""

    def __init__(self, items: list[CampaignItem], offset: float) -> None:
        self.items = items
        self.i, self.t0, self.n, self.t_last = 0, offset, 0, offset

    def product(self, now: float) -> str:
        while True:
            it = self.items[self.i]
            if it.duration is not None and now >= self.t0 + it.duration - 1e-9:
                self._next(self.t0 + it.duration)
            elif it.count is not None and self.n >= it.count:
                self._next(self.t_last)
            else:
                return it.product

    def _next(self, t0: float) -> None:
        self.i = (self.i + 1) % len(self.items)
        self.t0, self.n = t0, 0

    def made(self, product: str, now: float) -> None:
        """A part of `product` was finished at `now` (counts for a count item once its plan started)."""
        if product == self.items[self.i].product and now >= self.t0 - 1e-9:
            self.n += 1
            self.t_last = now


class OutRes:
    """Output pallet places of a generator: `n` places (None = unlimited, all at the pick point)."""

    def __init__(self, env: simpy.Environment, n: int | None, pts: list, pick) -> None:
        self.res = simpy.Resource(env, capacity=n) if n else None
        self.free = list(range(n)) if n else []
        self.pts, self.pick = pts, pick

    def release(self, slot: int, req) -> None:
        self.free.append(slot)
        self.free.sort()
        self.res.release(req)


@dataclass
class Ticket:
    """Reservations a part holds for its next machine (input buffer and/or WIP area slot)."""

    buf: object = None
    area: AreaRes | None = None
    area_req: object = None
    slot: int | None = None  # index into AreaRes.places -> floor place
    level: int = 1  # level taken on arrival (AreaRes.park)
    key: str = ""  # lane key in a ruled area
    born: float = 0.0  # born_at of the part (finish at its previous station)
    kit: Kit | None = None  # set when the part is delivered to an assembly kit
    lane_req: object = None


class Kit:
    """Assembly point of one product at one machine: a waiting lane per component."""

    def __init__(self, env: simpy.Environment, mr: MachineRes, prod: Product) -> None:
        self.env, self.mr, self.prod = env, mr, prod
        self.need = dict(prod.components)
        self.waiting: dict[str, list] = {c: [] for c in self.need}  # (pid, ticket, t_in)
        self.inbound = {c: 0 for c in self.need}  # reserved, still travelling
        self.lanes = {c: simpy.Resource(env, capacity=q * prod.kit_buffer) if prod.kit_buffer else None
                      for c, q in self.need.items()}
        self.signal = env.event()

    def ready(self) -> bool:
        return all(len(self.waiting[c]) >= q for c, q in self.need.items())

    def fill(self) -> float:
        """How complete the next kit is (0..1), counting parts on their way."""
        return sum(min(len(self.waiting[c]) + self.inbound[c], q) / q for c, q in self.need.items()) / len(self.need)

    def lane_full(self, c: str) -> bool:
        ln = self.lanes[c]
        return ln is not None and ln.count + len(ln.queue) >= ln.capacity

    def poke(self) -> None:
        if not self.signal.triggered:
            self.signal.succeed()


@dataclass
class Pile:
    """Parts collected beside a station, waiting to be moved as a transfer batch."""

    rule: TransportRule
    frm: str
    pt: tuple[float, float]
    items: list = field(default_factory=list)  # (pid, product, step k, event)
    gen: int = 0  # bumps on every dispatch (invalidates old max_wait timers)


class Worker:
    """A person (worker / driver) or a vehicle unit of a mover pool, with its position."""

    def __init__(self, wid: str, pool) -> None:
        self.id = wid
        self.pool = pool
        self.x, self.y = pool.home_x, pool.home_y
        self.skills = set(getattr(pool, "all_skills", []))
        self.off = False  # away (break / off shift) or about to go once its task is done
        self.wake: simpy.Event | None = None  # fires when a busy vehicle that should go off becomes free


@dataclass
class Task:
    """A trip waiting for a vehicle (and driver) in the task queue."""

    prio: int
    t_ready: float
    seq: int
    origin: tuple[float, float]
    pools: list[str]
    leg: str
    ev: simpy.Event


@dataclass
class Stock:
    """One consumable at one machine (stock, amount ordered and on its way)."""

    s: Supply
    prod: Product  # the delivery part (id = item, exit = the machine)
    stock: float
    on_order: float = 0.0
    ev: simpy.Event | None = None  # a starved job waits on it


class Model:
    def __init__(self, sc: Scenario, seed: int | None = None) -> None:
        self.sc = sc
        self.env = simpy.Environment()
        self.rng = random.Random(sc.run.seed if seed is None else seed)
        self.log = EventLog()
        self.paths = PathService(sc)
        cut = [w for w in validate_routes(sc, self.paths) if is_error(w)]
        if cut:  # never let parts, workers or movers walk through a wall
            raise RouteError("; ".join(cut))
        self.machines = {m.id: MachineRes(self.env, m) for m in sc.machines}
        self.by_type: dict[str, list[MachineRes]] = {}  # machines routings send parts to (no generators)
        for mr in self.machines.values():
            if not mr.m.generator:
                self.by_type.setdefault(mr.m.type, []).append(mr)
        # generators: output places, campaign plan; parts holding an output place until picked up
        self.outputs: dict[str, OutRes] = {}
        self.plans: dict[str, Plan] = {}
        for m in sc.machines:
            if m.generator:
                n = m.output_slots
                pts = self.paths.output_places(m.id, n or 1)
                self.outputs[m.id] = OutRes(self.env, n, pts, pts[0])
                items = m.campaign or [CampaignItem(product=sc.generator_products(m)[0])]
                self.plans[m.id] = Plan(items, m.start_offset)
        self.out_hold: dict[str, tuple[OutRes, int, simpy.Resource]] = {}
        # all people in one FilterStore; an operation or a vehicle takes a worker with the right skill
        self.people = simpy.FilterStore(self.env)
        for pool in sc.workers:
            for k in range(pool.count):
                self.people.items.append(Worker(f"{pool.id}-{k + 1}", pool))
        self.products = {p.id: p for p in sc.products}
        self._part_no = 0
        self.areas = {a.id: AreaRes(self.env, a, self.log) for a in sc.layout.wip_areas}
        self.area_of = {mid: self.areas[a.id] for a in sc.layout.wip_areas for mid in a.machines}
        self.conveyors: dict[tuple[str, str], Conveyor] = {(c.start, c.end): c for c in sc.layout.conveyors}
        self.belt_res = {c.id: simpy.Resource(self.env, capacity=c.capacity)
                         for c in sc.layout.conveyors if c.capacity}
        # assembly: component -> assembled product, and one kit per (product, assembly machine)
        self.parent = {c: p for p in sc.products for c in p.components}
        self.kits: dict[str, list[Kit]] = {}
        for p in sc.products:
            if p.assembled:
                mtype = p.routing[0].machine_type
                if not self.by_type.get(mtype):
                    raise ValueError(f"Product {p.id}: no machine of type {mtype} for its assembly")
                self.kits[p.id] = [Kit(self.env, mr, p) for mr in self.by_type[mtype]]
        for kits in self.kits.values():
            for kit in kits:
                ar = self.area_of.get(kit.mr.m.id)
                if ar is not None and ar.ruled:  # kits take their components in arrival order
                    a = ar.a
                    if a.min_dwell > 0 or a.pick_rule != "fifo" or a.lane_key != "none":
                        raise ValueError(f"WIP area {a.id}: min dwell / pick rule / lane key are not supported in "
                                         f"front of assembly machine {kit.mr.m.id}")
                    ar.ruled = False
        self.born: dict[str, float] = {}  # part id -> earliest arrival among its (sub)components
        self.order_of: dict[str, str] = {}  # part id -> order it belongs to
        self.amounts: dict[str, dict[str, float]] = {}  # part id -> its amounts (Product.attrs, after scrap)
        self.bins: dict[str, dict[str, float]] = {}  # machine -> scrap in its bin (not yet full)
        self.stocks: dict[str, list[Stock]] = {}  # machine -> its consumables
        for su in sc.supplies:
            self.stocks.setdefault(su.machine, []).append(
                Stock(su, Product(id=su.item, color="#9e9e9e", sink=su.machine), su.start_stock))
        self.supply_items = {su.item for su in sc.supplies}
        # material handling
        self.mover_pools = {p.id: p for p in sc.movers}
        self.mover_stores: dict[str, simpy.FilterStore] = {}
        for pool in sc.movers:
            st = self.mover_stores[pool.id] = simpy.FilterStore(self.env)
            for k in range(pool.count):
                st.items.append(Worker(f"{pool.id}-{k + 1}", pool))
        self.piles: dict[tuple[str, str], Pile] = {}
        self._rules: dict[tuple[str, str], TransportRule | None] = {}
        self._trip_no = 0
        self.pending: dict[str, int] = {}  # station -> parts reserved there but still on a pile / in a trip
        # Task queue: free vehicle units per pool, waiting tasks, vehicles waiting for a driver
        self.tasking = sc.uses_tasks
        self.free_units = {p: list(st.items) for p, st in self.mover_stores.items()} if self.tasking else {}
        self.tasks: list[Task] = []
        self._task_no = 0
        self.nodrv: dict[str, tuple[float, Worker]] = {}  # vehicle id -> (since, unit) while no driver is free

    # --- helpers --------------------------------------------------------
    def _move(self, entity: str, etype: str, a, b, speed: float, path=None, via: str | None = None,
              dur: float | None = None, **extra):
        pts = path if path is not None else self.paths.path(a, b)
        d = polyline_length(pts)
        if dur is None:
            dur = d / speed if speed > 0 else 0.0
        attrs = {"dist": d, "path": [(round(x, 3), round(y, 3)) for x, y in pts], **extra}
        if via:
            attrs["via"] = via
        self.log.log(t=self.env.now, entity=entity, etype=etype, event="move",
                     x0=a[0], y0=a[1], x1=b[0], y1=b[1], dur=dur, attrs=attrs)
        if dur > 0:
            yield self.env.timeout(dur)

    def _travel(self, pid: str, here, frm: str, to: str, dest):
        """Carry a part from `here` (station `frm`) to point `dest` (station `to`), on a belt if any."""
        leg = f"{frm}>{to}"
        conv = self.conveyors.get((frm, to))
        if conv is None:
            yield from self._move(pid, "part", here, dest, self.sc.run.part_speed, leg=leg)
            return
        belt = self.paths.conveyor_points(conv)
        if self.paths.distance(here, belt[0]) > 0.05:
            yield from self._move(pid, "part", here, belt[0], self.sc.run.part_speed, leg=leg)
        req = None
        if conv.id in self.belt_res:
            req = self.belt_res[conv.id].request()
            yield req
        yield from self._move(pid, "part", belt[0], belt[-1], conv.speed, path=belt, via=conv.id, leg=leg)
        if req is not None:
            self.belt_res[conv.id].release(req)
        if self.paths.distance(belt[-1], dest) > 0.05:
            yield from self._move(pid, "part", belt[-1], dest, self.sc.run.part_speed, leg=leg)

    def _go(self, pid: str, here, frm: str, to: str, stop, arrived: bool):
        """Travel to `stop` unless a mover already dropped the part nearby (then just step in)."""
        if not arrived:
            yield from self._travel(pid, here, frm, to, stop)
        elif math.dist(here, stop) > 0.05:
            yield from self._move(pid, "part", here, stop, self.sc.run.part_speed)

    def _poke(self, mr: MachineRes) -> None:
        """The machine's state changed: let the puller of its ruled WIP area look again."""
        ar = self.area_of.get(mr.m.id)
        if ar is not None and ar.ruled:
            ar.changed()

    def _full(self, mr: MachineRes) -> bool:
        ar = self.area_of.get(mr.m.id)
        return mr.full or (ar is not None and ar.full)

    def _choose(self, mtype: str, here, frm: str = "", prefer: str | None = None) -> MachineRes:
        """`prefer` keeps a transfer batch together on one machine while it has room."""
        cands = self.by_type[mtype]
        return min(cands, key=lambda mr: (not self._reaches(here, frm, mr.m.id), self._full(mr), prefer is not None and mr.m.id != prefer,
                                          (frm, mr.m.id) not in self.conveyors, mr.load,
                                          self.paths.distance(here, self.paths.access_point(mr.m.id))))

    def _reaches(self, here, frm: str, mid: str) -> bool:
        """Can a part at `here` (station `frm`) get to machine `mid` - on foot or by belt?
        Machines behind a wall are never chosen (validation made sure another one is reachable)."""
        dest = self.paths.access_point(mid)
        if self.paths.reachable(here, dest):
            return True
        conv = self.conveyors.get((frm, mid))
        if conv is None:
            return False
        belt = self.paths.conveyor_points(conv)
        return self.paths.reachable(here, belt[0]) and self.paths.reachable(belt[-1], dest)

    def _reserve(self, mr: MachineRes, prod: Product | None = None, frm: str = "", floor: bool = False):
        """Reserve mr's input buffer slot and WIP-area slot (waits while either is full).
        In a ruled area the place comes from a lane that takes the part's key (product / origin `frm`)."""
        tk = Ticket()
        if mr.buf is not None:
            tk.buf = mr.buf.request()
            yield tk.buf
        ar = self.area_of.get(mr.m.id)
        if ar is not None and ar.ruled:
            tk.area, tk.key = ar, ar.key_for(prod, frm)
            tk.slot = yield from ar.reserve(tk.key, floor)
        elif ar is not None:
            tk.area, tk.area_req = ar, ar.res.request()
            yield tk.area_req
            tk.slot = ar.free.pop(0)
        return tk

    def _new_pid(self) -> str:
        self._part_no += 1
        return f"P{self._part_no}"

    def _choose_kit(self, par: Product, comp: str, here, frm: str, prefer: str | None = None) -> Kit:
        return min(self.kits[par.id], key=lambda kt: (
            not self._reaches(here, frm, kt.mr.m.id), kt.lane_full(comp), prefer is not None and kt.mr.m.id != prefer,
            (frm, kt.mr.m.id) not in self.conveyors, -kt.fill(), kt.mr.load,
            self.paths.distance(here, self.paths.access_point(kt.mr.m.id))))

    def _reserve_next(self, prod: Product, k: int, here, frm: str, prefer: str | None = None, floor: bool = False):
        """Reserve the station for routing step k: a machine, or - after the last step of a
        component - a lane slot of its assembly kit. Returns (MachineRes, Ticket) or None (= sink)."""
        if k < len(prod.routing):
            mr = self._choose(prod.routing[k].machine_type, here, frm, prefer)
            tk = yield from self._reserve(mr, prod, frm, floor)
            return mr, tk
        par = self.parent.get(prod.id)
        if par is None:
            return None
        kit = self._choose_kit(par, prod.id, here, frm, prefer)
        tk = Ticket(kit=kit)
        if kit.lanes[prod.id] is not None:
            tk.lane_req = kit.lanes[prod.id].request()
            yield tk.lane_req
        kit.inbound[prod.id] += 1
        return kit.mr, tk

    def _reserve_blocking(self, mr: MachineRes, pid: str, prod: Product, k: int, here):
        """Blocking after service: keep `mr` until the next station has room; log the blocked time."""
        t0 = self.env.now
        nxt = yield from self._reserve_next(prod, k, here, mr.m.id)
        if self.env.now > t0:
            self.log.log(t=t0, entity=mr.m.id, etype="machine", event="blocked", loc=mr.m.id,
                         dur=self.env.now - t0, attrs={"part": pid, "by": nxt[0].m.id if nxt else ""})
        return nxt

    # --- processes ------------------------------------------------------
    def source(self, arr):
        n = 0
        if arr.start > 0:
            yield self.env.timeout(arr.start)
        while arr.quantity is None or n < arr.quantity:
            yield self.env.timeout(arr.interarrival.sample(self.rng))
            n += 1
            pid = self._new_pid()
            self.born[pid] = self.env.now
            if arr.order:
                self.order_of[pid] = arr.order
            self.log.log(t=self.env.now, entity=pid, etype="part", event="arrive", loc="source",
                         x0=arr.source_x, y0=arr.source_y,
                         attrs={"product": arr.product, **self._new_amounts(pid, self.products[arr.product].attrs),
                                **({"order": arr.order} if arr.order else {})})
            self.env.process(self.fresh_part(pid, self.products[arr.product], (arr.source_x, arr.source_y)))

    def fresh_part(self, pid: str, prod: Product, here):
        born = self.env.now
        if self._rule("SOURCE", prod, 0):
            nxt = MANAGED
        else:
            nxt = yield from self._reserve_next(prod, 0, here, "SOURCE")  # waits at the source if full
        yield from self.part(pid, prod, here, 0, "SOURCE", nxt, born)

    def part(self, pid: str, prod: Product, here, k: int, frm: str, nxt, born: float | None = None,
             arrived: bool = False):
        """Run routing steps k.. of a part. `nxt` = reservation for step k, None = go to the sink,
        MANAGED = the leg is handled by a transport rule (batch + mover). `born` = when the part
        left station `frm` finished (arrival time at the source) - the start of its age.
        `arrived` = a mover already dropped it at the reserved station."""
        run = self.sc.run
        born = self.env.now if born is None else born
        while True:
            if nxt is MANAGED:
                nxt, here, arrived = yield from self._managed_leg(pid, prod, k, here, frm)
            if nxt is None:
                break
            mr, tk = nxt
            tk.born = born
            if tk.kit is not None:
                yield from self._deliver(pid, prod, here, frm, tk, arrived)
                return
            op = prod.routing[k]
            dest = self.paths.access_point(mr.m.id)
            stop = tk.area.pts[tk.slot] if tk.area else dest
            yield from self._go(pid, here, frm, mr.m.id, stop, arrived)
            here = stop
            ruled = tk.area is not None and tk.area.ruled
            if tk.area:
                tk.level = tk.area.park(tk.slot)
                self.log.log(t=self.env.now, entity=pid, etype="part", event="area_in", loc=tk.area.a.id,
                             x0=stop[0], y0=stop[1],
                             attrs={"machine": mr.m.id, "product": prod.id, **tk.area.where(tk.slot, tk.level),
                                    "born_at": born, "origin": frm, **({"key": tk.key} if ruled else {})})
            self.log.log(t=self.env.now, entity=pid, etype="part", event="queue", loc=mr.m.id)
            if ruled:
                req = yield from self._wait_pick(pid, tk, mr)
            else:
                req = mr.res.request(priority=0)
                yield req
            if tk.buf is not None:
                mr.buf.release(tk.buf)  # leaves the waiting room, enters service
            if tk.area:  # free the parking slot and walk to the machine
                self._free_slot(pid, tk, mr, prod)
                yield from self._move(pid, "part", here, dest, run.part_speed)
                here = dest
            use = yield from self._use_supply(mr.m, [pid])
            worker = yield from self._call_worker(op, dest)
            t_proc, setup = self._proc_time(mr, prod, [pid])
            attrs = {"product": prod.id, "op": k, "worker": worker.id if worker else None}
            ev = self.log.log(t=self.env.now, entity=mr.m.id, etype="machine", event="start", loc=mr.m.id, dur=t_proc,
                              attrs={**attrs, "part": pid, **use, **setup})
            self.log.log(t=self.env.now, entity=pid, etype="part", event="start", loc=mr.m.id, dur=t_proc, attrs=attrs)
            yield from self._work(mr, t_proc, ev)
            k_next = self._next_step(op, k)
            if k_next != k + 1:
                attrs = {**attrs, "next": k_next + 1}
            self.log.log(t=self.env.now, entity=mr.m.id, etype="machine", event="finish", loc=mr.m.id, attrs={**attrs, "part": pid})
            self.log.log(t=self.env.now, entity=pid, etype="part", event="finish", loc=mr.m.id, attrs=attrs)
            self._scrap(mr.m, op, prod, k, [pid])
            born = self.env.now
            if worker:
                yield from self._release_worker(worker)
            frm = mr.m.id
            if self._rule(frm, prod, k_next):
                nxt = MANAGED  # leave the machine at once; the part waits on the pile beside it
            else:
                nxt = yield from self._reserve_blocking(mr, pid, prod, k_next, here)
            mr.res.release(req)  # (blocking after service keeps the machine until the next station has room)
            self._poke(mr)
            k = k_next
            arrived = False
        out = prod.sink or "SINK"
        sink = self.paths.station_point(out)
        yield from self._go(pid, here, frm, out, sink, arrived)
        amt = self.amounts.pop(pid, None)
        order = self.order_of.pop(pid, None)
        self.log.log(t=self.env.now, entity=pid, etype="part", event="exit", loc="sink", x0=sink[0], y0=sink[1],
                     attrs={"product": prod.id, **({"part_attrs": amt} if amt else {}),
                            **({"at": prod.sink} if prod.sink else {}), **({"order": order} if order else {})})

    def _free_slot(self, pid: str, tk: Ticket, mr: MachineRes, prod_id) -> None:
        ar = tk.area
        ar.leave(tk.slot, tk.level)
        if not ar.ruled:
            ar.free.append(tk.slot)
            ar.free.sort()
            ar.res.release(tk.area_req)
        self.log.log(t=self.env.now, entity=pid, etype="part", event="area_out", loc=ar.a.id,
                     attrs={"machine": mr.m.id, "product": getattr(prod_id, "id", prod_id), **ar.where(tk.slot, tk.level),
                            "age": self.env.now - tk.born})
        if ar.ruled:
            ar.release(tk.slot)

    # --- ruled WIP areas: dwell and pick rules ------------------------------
    def _wait_pick(self, pid: str, tk: Ticket, mr: MachineRes):
        """Stand on the place until the machine's puller picks this part; returns the granted
        machine request."""
        ar = tk.area
        ar.seq += 1
        e = Parked(pid, tk, mr.m.id, tk.born, ar.seq, self.env.event(), ready=ar.a.min_dwell <= 0)
        ar.at[tk.slot] = e
        mr.held += 1
        if not e.ready:
            t_ready = tk.born + ar.a.min_dwell
            if t_ready <= self.env.now:
                self._ready(ar, e)
            else:
                self.env.process(self._ready_timer(ar, e, t_ready))
        ar.changed()
        req = yield e.go
        return req

    def _ready_timer(self, ar: AreaRes, e: Parked, t_ready: float):
        yield self.env.timeout(t_ready - self.env.now)
        self._ready(ar, e)
        ar.changed()

    def _ready(self, ar: AreaRes, e: Parked) -> None:
        e.ready = True
        self.log.log(t=self.env.now, entity=e.pid, etype="part", event="ready", loc=ar.a.id,
                     attrs={"machine": e.mid, "born_at": e.born, "age": self.env.now - e.born,
                            **ar.where(e.tk.slot, e.tk.level)})

    def puller(self, mr: MachineRes, ar: AreaRes):
        """Machine `mr` pulls its next part from ruled area `ar` by the pick rule. While the machine
        has a free slot and parts stand in the area for it but none may go, it is `starved`
        (reason not_ready: not aged yet, under another pallet, behind its lane head or lane not released)."""
        m = mr.m
        t_wait = None
        while True:
            e = ar.choose(m.id)
            idle = mr.res.count < m.capacity and not mr.res.queue
            if e is None:
                if t_wait is None and idle and ar.holds(m.id):
                    t_wait = self.env.now
                elif t_wait is not None and not idle:
                    self._starved(mr, ar, t_wait)
                    t_wait = None
                yield ar.sig
                continue
            if t_wait is not None:
                self._starved(mr, ar, t_wait)
                t_wait = None
            req = mr.res.request(priority=0)
            yield req
            e = ar.choose(m.id)
            if e is None:
                mr.res.release(req)
                continue
            del ar.at[e.tk.slot]
            mr.held -= 1
            e.go.succeed(req)

    def _starved(self, mr: MachineRes, ar: AreaRes, t0: float) -> None:
        if self.env.now > t0:
            self.log.log(t=t0, entity=mr.m.id, etype="machine", event="starved", loc=mr.m.id, dur=self.env.now - t0,
                         attrs={"reason": "not_ready", "area": ar.a.id})

    # --- generator machines -------------------------------------------
    def generator(self, mr: MachineRes):
        """Fill parts without input, one after the other, on free output places (blocked when none
        is free); change over when the campaign switches product."""
        m, out, plan = mr.m, self.outputs[mr.m.id], self.plans[mr.m.id]
        dest = self.paths.access_point(m.id)
        while True:
            slot = req_o = None
            if out.res is not None:
                t0 = self.env.now
                req_o = out.res.request()
                yield req_o
                slot = out.free.pop(0)
                if self.env.now > t0:
                    self.log.log(t=t0, entity=m.id, etype="machine", event="blocked", loc=m.id,
                                 dur=self.env.now - t0, attrs={"reason": "output_full", "by": ""})
            req = mr.res.request(priority=0)
            yield req  # (a breakdown queued ahead gets the machine first)
            prod = self.products[plan.product(self.env.now)]
            if mr.last_product not in (None, prod.id) and m.setup_time:
                d = m.setup_time.sample(self.rng)
                self.log.log(t=self.env.now, entity=m.id, etype="machine", event="changeover", loc=m.id, dur=d,
                             attrs={"from": mr.last_product, "to": prod.id})
                yield self.env.timeout(d)
            if mr.last_product not in (None, prod.id) and m.setup_scrap:
                self._setup_scrap(m, prod)
            mr.last_product = prod.id
            here = out.pts[slot] if slot is not None else out.pick
            pid = self._new_pid()
            self.born[pid] = self.env.now
            self.log.log(t=self.env.now, entity=pid, etype="part", event="arrive", loc=m.id, x0=here[0], y0=here[1],
                         attrs={"product": prod.id, **({"place": slot + 1} if slot is not None else {}),
                                **self._new_amounts(pid, prod.attrs)})
            op = prod.routing[0]
            use = yield from self._use_supply(m, [pid])
            worker = yield from self._call_worker(op, dest)
            t_fill = self._op_time(m, prod.id, [pid])
            attrs = {"product": prod.id, "op": 0, "worker": worker.id if worker else None}
            self.log.log(t=self.env.now, entity=m.id, etype="machine", event="start", loc=m.id, dur=t_fill,
                         attrs={**attrs, "part": pid, **use})
            self.log.log(t=self.env.now, entity=pid, etype="part", event="start", loc=m.id, dur=t_fill, attrs=attrs)
            yield self.env.timeout(t_fill)
            self.log.log(t=self.env.now, entity=m.id, etype="machine", event="finish", loc=m.id,
                         attrs={**attrs, "part": pid})
            self.log.log(t=self.env.now, entity=pid, etype="part", event="finish", loc=m.id, attrs=attrs)
            self._scrap(m, op, prod, 0, [pid])
            if worker:
                yield from self._release_worker(worker)
            plan.made(prod.id, self.env.now)
            mr.res.release(req)
            if slot is not None:
                self.out_hold[pid] = (out, slot, req_o)
            self.env.process(self.generated(pid, prod, m.id, here, slot, self.env.now))

    def generated(self, pid: str, prod: Product, frm: str, here, slot: int | None, t_fin: float):
        """A full part on its output place: wait for a mover (transport rule) or, moving on its own,
        for room at the next station; the place is free from the `pickup` on."""
        if self._rule(frm, prod, 1):
            nxt, here, arrived = yield from self._managed_leg(pid, prod, 1, here, frm, place=slot)
        else:
            self.log.log(t=self.env.now, entity=pid, etype="part", event="pile_in", loc=frm, x0=here[0], y0=here[1],
                         attrs={"product": prod.id, "to": self._target_type(prod, 1),
                                **({"place": slot + 1} if slot is not None else {})})
            nxt = yield from self._reserve_next(prod, 1, here, frm)
            dest = nxt[0].m.id if nxt else prod.sink or "SINK"
            self.log.log(t=self.env.now, entity=pid, etype="part", event="pickup", loc=frm,
                         attrs={"mover": MOVER_SELF, "role": "self", "ready": t_fin, "leg": f"{frm}>{dest}"})
            self._picked(pid)
            arrived = False
        yield from self.part(pid, prod, here, 1, frm, nxt, t_fin, arrived)

    def _picked(self, pid: str) -> None:
        """The part left its generator output place: free the place."""
        hold = self.out_hold.pop(pid, None)
        if hold is not None:
            out, slot, req = hold
            out.release(slot, req)

    def _release_worker(self, worker: Worker):
        """Put a worker back; with the task queue on, a free person may now drive a waiting vehicle."""
        yield self.people.put(worker)
        if self.tasking:
            self._assign()

    def _call_worker(self, op, dest):
        if not op.skill:
            return None
        reach = self.paths.reachable
        skill = op.skill
        worker = yield self.people.get(lambda w: skill in w.skills and not w.off
                                       and reach((w.pool.home_x, w.pool.home_y), dest))
        yield from self._move(worker.id, "worker", (worker.x, worker.y), dest, worker.pool.speed)
        worker.x, worker.y = dest
        return worker

    # --- consumables ---------------------------------------------------
    def _use_supply(self, m: Machine, pids: list[str]):
        """Take what a job on `m` uses from its stocks; wait (`starved`, reason supply) while one is short.
        Returns the start-event attrs that record the use (none for a machine without supplies)."""
        sts = self.stocks.get(m.id)
        if not sts:
            return {}
        use: dict[str, float] = {}
        for st in sts:
            su = st.s
            base = (sum(self.amounts.get(p, {}).get(su.use_attr, 0.0) for p in pids) if su.use_attr else len(pids))
            need = su.use_per * base
            if st.stock < need - 1e-9:
                t0 = self.env.now
                self._order(st, need)
                while st.stock < need - 1e-9:
                    st.ev = self.env.event()
                    yield st.ev
                self.log.log(t=t0, entity=m.id, etype="machine", event="starved", loc=m.id, dur=self.env.now - t0,
                             attrs={"reason": "supply", "item": su.item})
            st.stock -= need
            use[su.item] = need
            self._order(st)
        return {"use": use}

    def _order(self, st: Stock, need: float = 0.0) -> None:
        """Order deliveries while stock + on order is at the reorder point or below what a waiting job needs."""
        su = st.s
        while st.stock + st.on_order <= su.reorder_point + 1e-9 or st.stock + st.on_order < need - 1e-9:
            st.on_order += su.unit_qty
            self.env.process(self.deliver(st))

    def deliver(self, st: Stock):
        """One delivery: a part named after the item appears at the depot and goes to the machine (transport rule
        start = the item), where it is used up (`consume`, attrs.supply) and fills the stock."""
        su, prod = st.s, st.prod
        pid = self._new_pid()
        here = (su.source_x, su.source_y)
        self.log.log(t=self.env.now, entity=pid, etype="part", event="arrive", loc=su.item, x0=here[0], y0=here[1],
                     attrs={"product": su.item, "supply": su.machine, "qty": su.unit_qty})
        arrived = False
        if self._rule(su.item, prod, 0):
            _nxt, here, arrived = yield from self._managed_leg(pid, prod, 0, here, su.item)
        yield from self._go(pid, here, su.item, su.machine, self.paths.access_point(su.machine), arrived)
        self.log.log(t=self.env.now, entity=pid, etype="part", event="consume", loc=su.machine,
                     attrs={"product": su.item, "supply": su.machine, "qty": su.unit_qty})
        st.stock += su.unit_qty
        st.on_order -= su.unit_qty
        if st.ev is not None and not st.ev.triggered:
            st.ev.succeed()

    def _new_amounts(self, pid: str, attrs: dict[str, float]) -> dict:
        """Give a new part its amounts; returns the event attrs that record them (none without amounts)."""
        if not attrs:
            return {}
        self.amounts[pid] = dict(attrs)
        return {"part_attrs": dict(attrs)}

    def _op_time(self, m: Machine, prod_id: str, pids: list[str]) -> float:
        """Minutes for one job: the drawn time, or with `rate_attr` the parts' amount / the drawn rate."""
        d = m.time_for(prod_id).sample(self.rng)
        if not m.rate_attr:
            return d
        amount = 0.0
        for pid in pids:
            a = self.amounts.get(pid, {})
            if m.rate_attr not in a:
                raise ValueError(f"Machine {m.id} works by {m.rate_attr} (rate_attr), but product {prod_id} "
                                 f"has no attribute {m.rate_attr}")
            amount += a[m.rate_attr]
        return amount / d if d > 1e-12 else 0.0

    def _scrap(self, m: Machine, op, prod: Product, k: int, pids: list[str]) -> None:
        """Take the step's scrap share off each part's amounts and log what was lost."""
        if op.scrap_rate <= 0:
            return
        for pid in pids:
            a = self.amounts.get(pid)
            if not a:
                continue
            lost = {key: v * op.scrap_rate for key, v in a.items()}
            for key, v in lost.items():
                a[key] -= v
            self.log.log(t=self.env.now, entity=m.id, etype="machine", event="scrap", loc=m.id,
                         attrs={"part": pid, "product": prod.id, "op": k, "amounts": lost})
            self._to_bin(m, lost)

    def _setup_scrap(self, m: Machine, prod: Product) -> None:
        """Material lost when the machine changes product (setup / campaign changeover)."""
        lost = dict(m.setup_scrap)
        self.log.log(t=self.env.now, entity=m.id, etype="machine", event="scrap", loc=m.id,
                     attrs={"product": prod.id, "setup": True, "amounts": lost})
        self._to_bin(m, lost)

    def _to_bin(self, m: Machine, lost: dict[str, float]) -> None:
        """Put scrap into the machine's bin; each time it holds the bin size, a full bin leaves as a
        part of `scrap_product` (its amounts = the bin's content) and an empty bin takes its place."""
        size = m.bin_size
        if size is None:
            return
        attr, cap = size
        b = self.bins.setdefault(m.id, {})
        for key, v in lost.items():
            b[key] = b.get(key, 0.0) + v
        while b.get(attr, 0.0) >= cap - 1e-9:
            share = min(1.0, cap / b[attr])
            full = {key: v * share for key, v in b.items()}
            for key, v in full.items():
                b[key] -= v
            prod = self.products[m.scrap_product]
            pid = self._new_pid()
            here = self.paths.access_point(m.id)
            self.born[pid] = self.env.now
            self.log.log(t=self.env.now, entity=pid, etype="part", event="arrive", loc=m.id, x0=here[0], y0=here[1],
                         attrs={"product": prod.id, "bin": m.id, **self._new_amounts(pid, full)})
            self.env.process(self.binned(pid, prod, m.id, here))

    def binned(self, pid: str, prod: Product, frm: str, here):
        """A full scrap bin beside machine `frm` goes its product's routing (e.g. a scrap processing station) to its exit."""
        nxt = MANAGED if self._rule(frm, prod, 0) else (yield from self._reserve_next(prod, 0, here, frm))
        yield from self.part(pid, prod, here, 0, frm, nxt, self.env.now)

    def _next_step(self, op, k: int) -> int:
        """Routing index after step k - the next one, or a `goto` target drawn by its share."""
        if not op.goto:
            return k + 1
        u, acc = self.rng.random(), 0.0
        for to, share in op.goto.items():
            acc += share
            if u < acc:
                return to - 1
        return k + 1

    def _work(self, mr: MachineRes, dur: float, ev):
        """Process for `dur` minutes. On a machine with interrupting failures the job stops when it
        fails and goes on after the repair; `ev` (its machine `start`) is cut and the rest logged again."""
        if mr.fail is None:
            yield self.env.timeout(dur)
            return
        left = dur
        while True:
            t0, fail = self.env.now, mr.fail
            yield self.env.timeout(left) | fail
            left -= self.env.now - t0
            if left <= 1e-9:
                return
            ev.dur = self.env.now - ev.t  # the part done before the failure
            yield mr.repaired
            ev = self.log.log(t=self.env.now, entity=ev.entity, etype="machine", event="start", loc=ev.loc, dur=left,
                              attrs={**{k: v for k, v in ev.attrs.items() if k in ("product", "op", "worker", "part",
                                                                                     "parts")}, "resume": True})

    def _proc_time(self, mr: MachineRes, prod: Product, pids: list[str]) -> tuple[float, dict]:
        """Minutes for the job incl. a setup on a product change; the attrs that record the setup
        (`setup` = its minutes, none without one)."""
        t, setup = self._op_time(mr.m, prod.id, pids), {}
        if mr.m.setup_time and mr.last_product not in (None, prod.id):
            s = mr.m.setup_time.sample(self.rng)
            t += s
            setup = {"setup": s}
        if mr.m.setup_scrap and mr.last_product not in (None, prod.id):
            self._setup_scrap(mr.m, prod)
        mr.last_product = prod.id
        return t, setup

    def _deliver(self, pid: str, prod: Product, here, frm: str, tk: Ticket, arrived: bool = False):
        """Bring a component to its kit: park in the machine's WIP area if a slot is free
        (the lane limit, not the area, blocks upstream), then wait to be consumed."""
        kit = tk.kit
        mr = kit.mr
        dest = self.paths.access_point(mr.m.id)
        ar = self.area_of.get(mr.m.id)
        if ar is not None and not ar.full:
            tk.area, tk.area_req = ar, ar.res.request()
            yield tk.area_req  # granted at once
            tk.slot = ar.free.pop(0)
        stop = ar.pts[tk.slot] if tk.area else dest
        yield from self._go(pid, here, frm, mr.m.id, stop, arrived)
        if tk.area:
            tk.level = ar.park(tk.slot)
            self.log.log(t=self.env.now, entity=pid, etype="part", event="area_in", loc=ar.a.id, x0=stop[0],
                         y0=stop[1], attrs={"machine": mr.m.id, "product": prod.id, **ar.where(tk.slot, tk.level),
                                            "born_at": tk.born, "origin": frm})
        self.log.log(t=self.env.now, entity=pid, etype="part", event="kit_in", loc=mr.m.id,
                     x0=stop[0], y0=stop[1], attrs={"product": prod.id, "kit": kit.prod.id})
        kit.inbound[prod.id] -= 1
        kit.waiting[prod.id].append((pid, tk, self.env.now))
        kit.poke()

    def assembler(self, kit: Kit):
        """Takes one complete kit at a time and starts an assembly job for it."""
        while True:
            while not kit.ready():
                yield kit.signal
                kit.signal = self.env.event()
            taken = {c: [kit.waiting[c].pop(0) for _ in range(q)] for c, q in kit.need.items()}
            self.env.process(self.assemble(kit, taken))

    @staticmethod
    def _split(P: Product, kit_amt: dict[str, float]) -> list[float]:
        """Share of the kit's amounts each new part gets: `output_qty` equal shares, or with `output_per`
        one part per full amount and the rest on the last part."""
        if P.split is None:
            return [1.0 / P.output_qty] * P.output_qty
        attr, size = P.split
        total = kit_amt.get(attr, 0.0)
        n = max(1, math.ceil(total / size - 1e-9))
        if total <= 0:
            return [1.0]
        return [size / total] * (n - 1) + [(total - size * (n - 1)) / total]

    def assemble(self, kit: Kit, taken: dict[str, list]):
        mr, P = kit.mr, kit.prod
        op = P.routing[0]
        dest = self.paths.access_point(mr.m.id)
        with mr.res.request(priority=0) as req:
            yield req
            now = self.env.now
            kit_amt: dict[str, float] = {}
            used_amt = {pid: self.amounts.pop(pid, None) for lst in taken.values() for pid, _tk, _t in lst}
            for a in used_amt.values():
                for key, v in (a or {}).items():
                    kit_amt[key] = kit_amt.get(key, 0.0) + v
            shares = self._split(P, kit_amt)
            new_ids = [self._new_pid() for _ in shares]
            used, born = [], now
            order = next((o for lst in taken.values() for pid, _tk, _t in lst if (o := self.order_of.get(pid))), None)
            for c, lst in taken.items():
                for pid, tk, t_in in lst:
                    if tk.lane_req is not None:
                        kit.lanes[c].release(tk.lane_req)
                    if tk.area:
                        self._free_slot(pid, tk, mr, c)
                    self.log.log(t=now, entity=pid, etype="part", event="consume", loc=mr.m.id,
                                 attrs={"product": c, "into": new_ids, "kit": P.id, "wait": now - t_in,
                                        **({"part_attrs": used_amt[pid]} if used_amt[pid] else {})})
                    used.append(pid)
                    born = min(born, self.born.pop(pid, now))
                    self.order_of.pop(pid, None)
            for nid, share in zip(new_ids, shares):
                self.born[nid] = born
                if order:
                    self.order_of[nid] = order
                amt = {**P.attrs, **{key: v * share for key, v in kit_amt.items()}}
                self.log.log(t=now, entity=nid, etype="part", event="arrive", loc=mr.m.id, x0=dest[0], y0=dest[1],
                             attrs={"product": P.id, "from": used, "born": born, **self._new_amounts(nid, amt),
                                    **({"order": order} if order else {})})
            use = yield from self._use_supply(mr.m, new_ids)
            worker = yield from self._call_worker(op, dest)
            t_proc, setup = self._proc_time(mr, P, new_ids)
            attrs = {"product": P.id, "op": 0, "worker": worker.id if worker else None}
            ev = self.log.log(t=self.env.now, entity=mr.m.id, etype="machine", event="start", loc=mr.m.id,
                              dur=t_proc, attrs={**attrs, "part": new_ids[0], "parts": new_ids, "consumed": used, **use,
                                                 **setup})
            for nid in new_ids:
                self.log.log(t=self.env.now, entity=nid, etype="part", event="start", loc=mr.m.id, dur=t_proc, attrs=attrs)
            yield from self._work(mr, t_proc, ev)
            self.log.log(t=self.env.now, entity=mr.m.id, etype="machine", event="finish", loc=mr.m.id,
                         attrs={**attrs, "part": new_ids[0], "parts": new_ids})
            for nid in new_ids:
                self.log.log(t=self.env.now, entity=nid, etype="part", event="finish", loc=mr.m.id, attrs=attrs)
            self._scrap(mr.m, op, P, 0, new_ids)
            t_fin = self.env.now
            if worker:
                yield from self._release_worker(worker)
            nxts = []
            for nid in new_ids:
                if self._rule(mr.m.id, P, 1):
                    nxts.append(MANAGED)
                else:
                    nxts.append((yield from self._reserve_blocking(mr, nid, P, 1, dest)))
        for nid, nxt in zip(new_ids, nxts):
            self.env.process(self.part(nid, P, dest, 1, mr.m.id, nxt, t_fin))

    # --- material handling --------------------------------------------
    def _target_type(self, prod: Product, k: int) -> str:
        if k < len(prod.routing):
            return prod.routing[k].machine_type
        if prod.id in self.supply_items and prod.sink in self.machines:  # delivery: depot -> its machine
            return self.machines[prod.sink].m.type
        par = self.parent.get(prod.id)
        return par.routing[0].machine_type if par else "SINK"

    def _rule(self, frm: str, prod: Product, k: int) -> TransportRule | None:
        key = (frm, self._target_type(prod, k))
        if key not in self._rules:
            r = self.sc.transport_rule(*key)
            self._rules[key] = r if r is not None and r.managed else None
        return self._rules[key]

    def _peek(self, prod: Product, k: int, here, frm: str, prefer: str | None = None,
              floor: bool = False) -> tuple[str, float, bool]:
        """(next station id, parts it can hold waiting, is it full now?) without reserving."""
        if k < len(prod.routing):
            mr = self._choose(prod.routing[k].machine_type, here, frm, prefer)
            ar = self.area_of.get(mr.m.id)
            caps = ([mr.buf.capacity] if mr.buf is not None else []) + ([ar.cap] if ar is not None else [])
            full = self._full(mr)
            if ar is not None and ar.ruled:  # a lane area may have room, but not for this part's key
                full = mr.full or not ar.can_take(ar.key_for(prod, frm), floor)
            return mr.m.id, min(caps) if caps else math.inf, full
        par = self.parent.get(prod.id)
        if par is None:
            return prod.sink or "SINK", math.inf, False
        kit = self._choose_kit(par, prod.id, here, frm, prefer)
        lane = kit.lanes[prod.id]
        return kit.mr.m.id, lane.capacity if lane is not None else math.inf, kit.lane_full(prod.id)

    def _managed_leg(self, pid: str, prod: Product, k: int, here, frm: str, place: int | None = None):
        """Put the part on the pile beside `frm` and wait until a mover has taken it.
        A generator's part stays on its output place (`place`, 0-based; the pile point is place 1).
        Returns (reservation, position, arrived?)."""
        rule = self._rule(frm, prod, k)
        key = (frm, self._target_type(prod, k))
        pile = self.piles.get(key)
        if pile is None:
            out = self.outputs.get(frm)
            pile = self.piles[key] = Pile(rule, frm, out.pick if out is not None else self.paths.pile_point(frm, here))
        at = pile.pt
        if frm in self.outputs:
            at = here
        elif math.dist(here, pile.pt) > 0.05:  # put aside (instant)
            yield from self._move(pid, "part", here, pile.pt, 0, path=[here, pile.pt], dur=0.0)
        ev = self.env.event()
        pile.items.append((pid, prod, k, ev))
        self.log.log(t=self.env.now, entity=pid, etype="part", event="pile_in", loc=frm, x0=at[0], y0=at[1],
                     attrs={"product": prod.id, "to": key[1], **({"place": place + 1} if place is not None else {})})
        if len(pile.items) == 1 and rule.max_wait:
            self.env.process(self._pile_timer(pile, pile.gen))
        if len(pile.items) >= rule.batch:
            self._dispatch(pile, rule.batch)
        nxt, drop = yield ev
        return nxt, (drop if drop is not None else pile.pt), drop is not None

    def _pile_timer(self, pile: Pile, gen: int):
        yield self.env.timeout(pile.rule.max_wait)
        if pile.gen == gen and pile.items:
            self._dispatch(pile, len(pile.items))

    def _dispatch(self, pile: Pile, n: int) -> None:
        items, pile.items = pile.items[:n], pile.items[n:]
        pile.gen += 1
        if pile.items and pile.rule.max_wait:
            self.env.process(self._pile_timer(pile, pile.gen))
        self.env.process(self._carry(pile, items))

    def _pick_mover(self, rule: TransportRule, frm: str) -> str:
        if rule.mode == "first_free":
            return FIRST_FREE
        names = list(rule.movers)
        kind = names[0] if len(names) == 1 else self.rng.choices(names, weights=list(rule.movers.values()))[0]
        return MOVER_SELF if kind == MOVER_OPERATOR and frm not in self.machines else kind  # (source, depot)

    def _carry(self, pile: Pile, items: list):
        """Reserve the next station part by part (the batch waits on the pile for room) and send
        trips. A trip leaves early when the mover is full, the destination changes, the batch is
        larger than the destination can hold, or the destination is full only of parts still
        waiting for transport (`pending`) - so batches never deadlock each other."""
        rule, frm, origin = pile.rule, pile.frm, pile.pt
        kind = self._pick_mover(rule, frm)
        pools = [self.mover_pools[m] for m in rule.movers] if kind == FIRST_FREE else (
            [self.mover_pools[kind]] if kind in self.mover_pools else [])
        cap = min((p.capacity or 10 ** 9 for p in pools), default=10 ** 9)
        floor = any(not p.can_stack for p in pools)  # a vehicle that cannot stack needs an empty floor place
        t_ready = self.env.now
        load, dest = [], None
        for pid, prod, k, ev in items:
            st, room, full = self._peek(prod, k, origin, frm, dest, floor)
            stuck = full and self.pending.get(st, 0) >= room
            if load and (st != dest or len(load) >= min(cap, room) or stuck):
                yield from self._trip(kind, rule, frm, origin, dest, load, t_ready)
                load = []
            nxt = yield from self._reserve_next(prod, k, origin, frm, dest, floor)
            dest = nxt[0].m.id if nxt else prod.sink or "SINK"
            self.pending[dest] = self.pending.get(dest, 0) + 1
            load.append((pid, ev, nxt))
        if load:
            yield from self._trip(kind, rule, frm, origin, dest, load, t_ready)

    def _trip(self, kind: str, rule: TransportRule, frm: str, origin, dest: str, load: list, t_ready: float):
        run = self.sc.run
        drop = self.paths.station_point(dest, near=origin)
        leg = f"{frm}>{dest}"
        now = self.env.now
        if kind == MOVER_SELF:
            for pid, ev, nxt in load:
                self.log.log(t=now, entity=pid, etype="part", event="pickup", loc=frm,
                             attrs={"mover": MOVER_SELF, "role": "self", "ready": t_ready, "leg": leg})
                self._picked(pid)
                self.pending[dest] -= 1
                if rule.time is None and rule.handling == 0:
                    ev.succeed((nxt, None))  # walks on its own (belt if any) from the pile
                else:
                    self.env.process(self._timed_self(pid, rule, origin, drop, leg, ev, nxt))
            return
        self._trip_no += 1
        trip = self._trip_no  # other trips may start while this one waits for its vehicle
        pool, drv, extra, handling = None, None, {}, rule.handling
        if kind == MOVER_OPERATOR:
            mr = self.machines[frm]
            req = mr.res.request(priority=-1)  # waits for the running job, then the machine stands still
            yield req
            self._poke(mr)
            who, speed, role, t_away = f"{frm}-OP", run.operator_speed, "operator", self.env.now
        else:
            if self.tasking:
                pools = list(rule.movers) if kind == FIRST_FREE else [kind]
                w, drv = yield from self._get_vehicle(rule, pools, origin, leg)
            else:
                w = yield self.mover_stores[kind].get(lambda u: not u.off)
            pool = w.pool
            who, speed, role = w.id, pool.speed, pool.kind
            if not handling:
                handling = pool.handling
            if drv is not None:
                extra = {"driver": drv.id}
                if math.dist((drv.x, drv.y), (w.x, w.y)) > 0.05:  # gets off another vehicle / comes over
                    yield from self._move(drv.id, "worker", (drv.x, drv.y), (w.x, w.y), drv.pool.speed,
                                          role="driver", to=w.id)
                drv.x, drv.y = w.x, w.y
                t_on, on_at = self.env.now, (w.x, w.y)
            if math.dist((w.x, w.y), origin) > 0.05:
                yield from self._move(who, "mover", (w.x, w.y), origin, pool.empty_speed, role=role, load=0, **extra)
        for pid, _, _ in load:
            self.log.log(t=self.env.now, entity=pid, etype="part", event="pickup", loc=frm,
                         attrs={"mover": who, "role": role, "ready": t_ready, "leg": leg, "trip": trip,
                                **extra})
            self._picked(pid)
        h = handling / 2
        if h:
            yield self.env.timeout(h)  # loading
        stack = 0.0
        if pool is not None:  # into an area with levels the vehicle drives to the place
            drop, n_up = self._stack_drop(load, drop)
            stack = n_up * pool.stack_time
        path = self.paths.path(origin, drop)
        dur = rule.time.sample(self.rng) if rule.time else polyline_length(path) / speed
        for pid, _, _ in load:
            self._log_ride(pid, origin, drop, path, dur, who, leg, handling)
        yield from self._move(who, "mover", origin, drop, speed, path=path, dur=dur, role=role, load=len(load),
                              leg=leg, handling=handling, trip=trip, **extra)
        if h or stack:
            yield self.env.timeout(h + stack)  # unloading (+ lifting onto upper levels)
        for pid, ev, nxt in load:
            self.log.log(t=self.env.now, entity=pid, etype="part", event="drop", loc=dest,
                         attrs={"mover": who, "leg": leg, **extra})
            self.pending[dest] -= 1
            ev.succeed((nxt, drop))
        if kind == MOVER_OPERATOR:
            yield from self._move(who, "mover", drop, origin, speed, role=role, load=0)
            self.log.log(t=t_away, entity=frm, etype="machine", event="away", loc=frm,
                         dur=self.env.now - t_away, attrs={"leg": leg, "parts": len(load), "trip": trip})
            mr.res.release(req)
            self._poke(mr)
        elif self.tasking:
            w.x, w.y = drop
            self.free_units[pool.id].append(w)
            if w.wake is not None:  # it should go off: its calendar process takes it now
                w.wake.succeed()
            if drv is not None:
                drv.x, drv.y = drop
                self.log.log(t=t_on, entity=drv.id, etype="worker", event="drive", x0=on_at[0], y0=on_at[1],
                             x1=drop[0], y1=drop[1], dur=self.env.now - t_on, attrs={"mover": who})
                yield self.people.put(drv)
            self._assign()
        else:
            w.x, w.y = drop
            yield self.mover_stores[kind].put(w)

    def _stack_drop(self, load: list, drop):
        """Where a vehicle unloads and how many pallets it lifts onto an upper level: parts going to an
        area with levels are put on their place (the first such part's place), else at the station."""
        n_up, at, seen = 0, None, {}
        for _, _, nxt in load:
            tk = nxt[1] if nxt else None
            ar = tk.area if tk is not None else None
            if ar is None or ar.a.levels <= 1:
                continue
            sp = ar.spot[tk.slot]
            lvl = len(ar.stacked.get(sp, ())) + seen.get((ar.a.id, sp), 0) + 1  # level it will get on arrival
            seen[(ar.a.id, sp)] = seen.get((ar.a.id, sp), 0) + 1
            n_up += lvl > 1
            if at is None:
                at = ar.pts[tk.slot]
        return (at if at is not None else drop), n_up

    # --- task queue ----------------------------------------------------
    def _get_vehicle(self, rule: TransportRule, pools: list[str], origin, leg: str):
        """Queue a trip as a task; returns (vehicle unit, driver or None) once one is assigned."""
        self._task_no += 1
        t = Task(rule.priority, self.env.now, self._task_no, origin, pools, leg, self.env.event())
        bisect.insort(self.tasks, t, key=lambda x: (-x.prio, x.t_ready, x.seq))  # highest priority, oldest first
        self._assign()
        w, drv = yield t.ev
        return w, drv

    def _driver_for(self, w: Worker, skill: str):
        """The free worker with `skill` who gets to vehicle `w` first: (worker, minutes) or (None, 0)."""
        best, best_t = None, 0.0
        for d in self.people.items:
            if skill not in d.skills or d.off or not self.paths.reachable((d.x, d.y), (w.x, w.y)):
                continue
            t = 0.0 if math.dist((d.x, d.y), (w.x, w.y)) <= 0.05 else self.paths.distance((d.x, d.y), (w.x, w.y)) / d.pool.speed
            if best is None or t < best_t:
                best, best_t = d, t
        return best, best_t

    def _options(self, t: Task, drivers: dict) -> list[tuple[Worker, Worker | None, float]]:
        """(free vehicle, driver, minutes until it is at the task's pile) for every way to serve `t` now."""
        out = []
        for pid in t.pools:
            pool = self.mover_pools[pid]
            for w in self.free_units[pid]:
                if w.off or not self.paths.reachable((w.x, w.y), t.origin):
                    continue
                drv, walk = None, 0.0
                if pool.driver_skill:
                    if w.id not in drivers:
                        drivers[w.id] = self._driver_for(w, pool.driver_skill)
                    drv, walk = drivers[w.id]
                    if drv is None:
                        continue
                far = 0.0 if math.dist((w.x, w.y), t.origin) <= 0.05 else self.paths.distance((w.x, w.y), t.origin)
                out.append((w, drv, walk + far / pool.empty_speed))
        return out

    def _pick_task(self):
        """Next (task, vehicle, driver): the highest-priority task some free vehicle (+ driver) can serve;
        among equal priorities the oldest with its nearest vehicle (fifo) or the closest pair (nearest).
        Tasks waiting at the same pile for the same pools are one group: only its oldest can go next."""
        groups: dict = {}
        for t in self.tasks:  # sorted: highest priority, then oldest
            groups.setdefault((t.prio, t.origin, tuple(t.pools)), t)
        drivers: dict = {}
        top, cands = None, []
        for t in groups.values():
            if top is not None and t.prio < top:
                break
            opts = self._options(t, drivers)
            if not opts:
                continue
            if self.sc.run.dispatch == "fifo":
                w, drv, _ = min(opts, key=lambda o: o[2])
                return t, w, drv
            top = t.prio
            cands += [(t, *o) for o in opts]
        if not cands:
            return None
        t, w, drv, _ = min(cands, key=lambda c: (c[3], c[0].t_ready, c[0].seq))
        return t, w, drv

    def _assign(self) -> None:
        """Match waiting tasks with free vehicles (+ free drivers), see `_pick_task`."""
        while self.tasks:
            pick = self._pick_task()
            if pick is None:
                break
            t, w, drv = pick
            self.tasks.remove(t)
            self.free_units[w.pool.id].remove(w)
            if drv is not None:
                self.people.items.remove(drv)
            self.log.log(t=t.t_ready, entity=w.id, etype="mover", event="task_wait", dur=self.env.now - t.t_ready,
                         attrs={"leg": t.leg, "priority": t.prio, "driver": drv.id if drv else None})
            t.ev.succeed((w, drv))
        self._watch_drivers()

    def _watch_drivers(self) -> None:
        """Log `no_driver` for a vehicle that stood free while a task waited for it and no driver was free."""
        now = self.env.now
        idle = {}
        for pid in {pid for t in self.tasks for pid in t.pools}:
            if self.mover_pools[pid].driver_skill:
                for w in self.free_units[pid]:
                    if not w.off:
                        idle[w.id] = w
        for wid, w in idle.items():
            self.nodrv.setdefault(wid, (now, w))
        for wid in [k for k in self.nodrv if k not in idle]:
            t0, w = self.nodrv.pop(wid)
            if now > t0:
                self.log.log(t=t0, entity=wid, etype="mover", event="no_driver", dur=now - t0,
                             attrs={"role": w.pool.kind})

    def _log_ride(self, pid: str, a, b, path, dur: float, via: str, leg: str, handling: float = 0.0):
        """A part riding with a mover: same path and duration as the mover's loaded move."""
        self.log.log(t=self.env.now, entity=pid, etype="part", event="move", x0=a[0], y0=a[1], x1=b[0], y1=b[1],
                     dur=dur, attrs={"dist": polyline_length(path), "path": [(round(x, 3), round(y, 3)) for x, y in path],
                                     "via": via, "leg": leg, "handling": handling})

    def _timed_self(self, pid: str, rule: TransportRule, origin, drop, leg: str, ev, nxt):
        """SELF mover with a measured time / handling: the part travels alone in that time."""
        path = self.paths.path(origin, drop)
        dur = (rule.time.sample(self.rng) if rule.time else polyline_length(path) / self.sc.run.part_speed)
        yield self.env.timeout(rule.handling / 2)
        yield from self._move(pid, "part", origin, drop, 0, path=path, dur=dur, leg=leg, handling=rule.handling)
        yield self.env.timeout(rule.handling / 2)
        self.log.log(t=self.env.now, entity=pid, etype="part", event="drop", loc=leg.split(">")[1],
                     attrs={"mover": MOVER_SELF, "leg": leg})
        ev.succeed((nxt, drop))

    def breakdowns(self, mr: MachineRes):
        """Non-preemptive failures: wait MTBF, queue ahead of waiting parts
        (priority -1), hold all slots for the repair time (MTTR)."""
        m = mr.m
        if m.preempt:
            yield from self._preempt_breakdowns(mr)
            return
        while True:
            yield self.env.timeout(m.mtbf.sample(self.rng))
            reqs = [mr.res.request(priority=-1) for _ in range(m.capacity)]
            yield simpy.AllOf(self.env, reqs)
            self._poke(mr)
            repair = m.mttr.sample(self.rng)
            self.log.log(t=self.env.now, entity=m.id, etype="machine", event="down", loc=m.id, dur=repair)
            yield self.env.timeout(repair)
            self.log.log(t=self.env.now, entity=m.id, etype="machine", event="up", loc=m.id)
            for r in reqs:
                mr.res.release(r)
            self._poke(mr)

    def _preempt_breakdowns(self, mr: MachineRes):
        """A failure stops the running jobs at once (`_work` waits for `repaired`); free slots are
        taken so no new job starts during the repair."""
        m = mr.m
        while True:
            yield self.env.timeout(m.mtbf.sample(self.rng))
            reqs = [mr.res.request(priority=-1) for _ in range(m.capacity)]
            mr.repaired = self.env.event()
            fail, mr.fail = mr.fail, self.env.event()
            fail.succeed()
            self._poke(mr)
            repair = m.mttr.sample(self.rng)
            self.log.log(t=self.env.now, entity=m.id, etype="machine", event="down", loc=m.id, dur=repair,
                         attrs={"preempt": True})
            yield self.env.timeout(repair)
            self.log.log(t=self.env.now, entity=m.id, etype="machine", event="up", loc=m.id)
            for r in reqs:
                if r.triggered:
                    mr.res.release(r)
                else:
                    r.cancel()
            done, mr.repaired = mr.repaired, None
            done.succeed()
            self._poke(mr)

    # --- calendars ---------------------------------------------------
    def shifts(self, kind: str, obj, off: list[tuple[float, float, str]]):
        """Take a worker / vehicle / machine away for each scheduled off time, once it is free."""
        ent = obj.m.id if kind == "machine" else obj.id
        etype = {"worker": "worker", "unit": "mover", "machine": "machine"}[kind]
        for t0, t1, why in off:
            if t0 > self.env.now:
                yield self.env.timeout(t0 - self.env.now)
            held = yield from self._take(kind, obj)
            end = t1 if why == "shift" else self.env.now + (t1 - t0)  # a late break still lasts its length
            if end <= self.env.now:
                self._give(kind, obj, held)
                continue
            self.log.log(t=self.env.now, entity=ent, etype=etype, event="off", loc=ent if kind == "machine" else "",
                         attrs={"reason": why, "until": end, "late": self.env.now - t0})
            yield self.env.timeout(end - self.env.now)
            self._give(kind, obj, held)
            self.log.log(t=self.env.now, entity=ent, etype=etype, event="on", loc=ent if kind == "machine" else "",
                         attrs={"reason": why})

    def _take(self, kind: str, obj):
        """Wait until the worker / vehicle / machine is free and take it out of service."""
        if kind == "machine":
            reqs = [obj.res.request(priority=-1) for _ in range(obj.m.capacity)]
            yield simpy.AllOf(self.env, reqs)  # waits for the running jobs (like a breakdown)
            self._poke(obj)
            return reqs
        obj.off = True  # no new task from now on
        if kind == "worker":
            yield self.people.get(lambda w: w is obj)
        elif not self.tasking:
            yield self.mover_stores[obj.pool.id].get(lambda u: u is obj)
        else:
            if obj not in self.free_units[obj.pool.id]:
                obj.wake = self.env.event()
                yield obj.wake
                obj.wake = None
            self.free_units[obj.pool.id].remove(obj)
            self._watch_drivers()
        return None

    def _give(self, kind: str, obj, held) -> None:
        if kind == "machine":
            for r in held:
                obj.res.release(r)
            self._poke(obj)
            return
        obj.off = False
        if kind == "worker":
            self.people.put(obj)
        elif not self.tasking:
            self.mover_stores[obj.pool.id].put(obj)
        else:
            self.free_units[obj.pool.id].append(obj)
        if self.tasking:
            self._assign()

    def _start_calendars(self, h: float) -> None:
        sc = self.sc
        for pool in sc.workers:
            cal = sc.calendar(pool.calendar)
            if cal is not None:
                for k, w in enumerate(w for w in self.people.items if w.pool is pool):
                    self.env.process(self.shifts("worker", w, cal.off_intervals(h, k)))
        for pool in sc.movers:
            cal = sc.calendar(pool.calendar)
            if cal is not None:
                for k, u in enumerate(self.mover_stores[pool.id].items):
                    self.env.process(self.shifts("unit", u, cal.off_intervals(h, k)))
        for cid in {m.calendar for m in sc.machines if m.calendar}:
            cal = sc.calendar(cid)
            for k, m in enumerate(m for m in sc.machines if m.calendar == cid):
                self.env.process(self.shifts("machine", self.machines[m.id], cal.off_intervals(h, k)))
        for m in sc.machines:  # planned maintenance = a break of pm_time every pm_every minutes
            if m.pm_every:
                n = int(h // m.pm_every)
                pm = [(i * m.pm_every, i * m.pm_every + m.pm_time, "maintenance") for i in range(1, n + 1)]
                self.env.process(self.shifts("machine", self.machines[m.id], pm))

    # --- run --------------------------------------------------------------
    def run(self, progress: Callable[[float], None] | None = None) -> SimResult:
        """Run to the horizon. `progress(fraction)` is called ~50 times on the way; it may raise
        (e.g. `Cancelled`) to stop the run. Running in chunks gives the same event order."""
        for arr in self.sc.arrivals:
            p = self.products[arr.product]
            if p.routing and p.routing[0].machine_type not in self.by_type:
                continue  # only generators make step 1 of this product: the arrival is ignored (validation warns)
            self.env.process(self.source(arr))
        for mid in self.outputs:
            self.env.process(self.generator(self.machines[mid]))
        for kits in self.kits.values():
            for kit in kits:
                self.env.process(self.assembler(kit))
        for mr in self.machines.values():
            if mr.m.mtbf and mr.m.mttr:
                self.env.process(self.breakdowns(mr))
        for mid, ar in self.area_of.items():
            if ar.ruled:
                self.env.process(self.puller(self.machines[mid], ar))
        for sts in self.stocks.values():  # stocks at or below their reorder point order at once
            for st in sts:
                self._order(st)
        h = self.sc.run.horizon
        self._start_calendars(h)
        if progress is None:
            self.env.run(until=h)
        else:
            steps = 50
            for k in range(1, steps + 1):
                progress((k - 1) / steps)
                self.env.run(until=h * k / steps)
            progress(1.0)
        return SimResult(self.log, self.sc, h)


class Cancelled(Exception):
    """Raised by a progress callback to stop a running simulation."""


def simulate(sc: Scenario, seed: int | None = None, progress: Callable[[float], None] | None = None) -> SimResult:
    return Model(sc, seed).run(progress)
