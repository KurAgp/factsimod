"""Scenario schema.

A Scenario holds everything needed to re-run a simulation. It is the single
source of truth shared by the engine, the layout service, the UI and Excel I/O.
All lengths are in metres, all times in minutes, speeds in metres per minute.
"""
from __future__ import annotations

import json
import math
import random
from pathlib import Path
from typing import ClassVar, Literal, NamedTuple

from pydantic import BaseModel, Field, model_validator


class Dist(BaseModel):
    """A random variable. Parameters depend on `kind`.

    const: a          exp: a = mean          uniform: a = low, b = high
    tri: a = low, b = mode, c = high         normal: a = mean, b = std (truncated at 0)
    lognormal: a = mean, b = std of the resulting distribution
    """

    kind: Literal["const", "exp", "uniform", "tri", "normal", "lognormal"] = "const"
    a: float
    b: float | None = None
    c: float | None = None

    @model_validator(mode="after")
    def _check_params(self) -> "Dist":
        k = self.kind
        if k in ("uniform", "tri", "normal", "lognormal") and self.b is None:
            raise ValueError(f"{k} distribution needs parameter b")
        if k == "tri" and self.c is None:
            raise ValueError("tri distribution needs parameter c (high)")
        if k == "uniform" and self.b < self.a:
            raise ValueError(f"uniform: high ({self.b}) < low ({self.a})")
        if k == "tri" and not (self.a <= self.b <= self.c):
            raise ValueError(f"tri: need low <= mode <= high, got {self.a}, {self.b}, {self.c}")
        if k in ("exp", "lognormal") and self.a <= 0:
            raise ValueError(f"{k}: mean must be > 0")
        return self

    def sample(self, rng: random.Random) -> float:
        k = self.kind
        if k == "const":
            return self.a
        if k == "exp":
            return rng.expovariate(1.0 / self.a)
        if k == "uniform":
            return rng.uniform(self.a, self.b)
        if k == "tri":
            return rng.triangular(self.a, self.c, self.b)
        if k == "normal":
            return max(0.0, rng.gauss(self.a, self.b))
        if k == "lognormal":
            import math

            sigma2 = math.log(1 + (self.b / self.a) ** 2)
            mu = math.log(self.a) - sigma2 / 2
            return rng.lognormvariate(mu, math.sqrt(sigma2))
        raise ValueError(k)

    def mean(self) -> float:
        k = self.kind
        if k in ("const", "exp", "normal", "lognormal"):
            return self.a
        if k == "uniform":
            return (self.a + self.b) / 2
        if k == "tri":
            return (self.a + self.b + self.c) / 3
        raise ValueError(k)


class Rect(BaseModel):
    x: float
    y: float
    w: float
    h: float


class Place(NamedTuple):
    """One pallet place of a WIP area at one level (1 = floor). lane / pos are 1-based; pos counts
    from the entry end of the lane."""

    x: float
    y: float
    level: int
    lane: int
    pos: int


def _fit(length: float, size: float, gap: float, every: int, aisle: float) -> int:
    """How many cells of `size` (with `gap` between them and an aisle after every `every`) fit."""
    n = max(1, int((length + gap + 1e-9) / (size + gap)))
    while n > 1 and n * (size + gap) - gap + ((n - 1) // every if every else 0) * aisle > length + 1e-9:
        n -= 1
    return n


class WipArea(BaseModel):
    """A marked floor zone where parts wait (staging / supermarket) before the listed machines.

    Parts queued for one of `machines` are parked on a place inside the rectangle and only walk
    to the machine when it is free. When the area is full, the upstream machine is blocked (or the
    part waits at the source).

    Places: pallets of `slot_w` x `slot_h` (x / y size) stand in lanes running along `lane_dir`;
    `gap` between pallets, an aisle of `aisle_w` after every `aisle_every` lanes, `levels` pallets
    stacked per place. The cells are spread evenly over the rectangle (defaults = the old 0.7 m
    grid). `rotation` 0 = lanes fill from their low-coordinate end (entry at -x / -y), 180 = from
    the high end. Fill order: lane 1 from the entry end to the back, bottom level first on each
    place. `capacity` None = places x levels; a larger capacity is cut to that (validation warns).

    Dwell and picking (defaults: parts go to their machine in arrival order):
    `min_dwell` minutes a part must age (from `born_at`, the finish at its previous station) before
    it may leave. `pick_rule`: `fifo` = the oldest parked part goes once it is ready; `oldest_ready`
    = the oldest of the ready parts; `lane_fifo` = a lane fills from pos 1 on and is emptied from
    pos 1 (the head must be ready); `lane_block` = a lane closes when full (or `lane_close_after`
    minutes after it opened) and is emptied last-in first-out once every part in it is ready - no
    new part enters until it is empty. `lane_key` keeps a lane to one key (product / origin station
    / both). The top pallet of a place always leaves before the one below.
    """

    id: str
    x: float  # lower-left corner
    y: float
    w: float = 3.0
    h: float = 2.0
    capacity: int | None = None
    machines: list[str] = Field(default_factory=list)  # machines this area feeds
    color: str = "#7cb342"
    slot_w: float = 0.7  # pallet size along x [m]
    slot_h: float = 0.7  # pallet size along y [m]
    gap: float = 0.0  # clearance between pallets [m]
    levels: int = 1  # pallets stacked on one place
    lane_dir: Literal["x", "y"] = "x"  # axis a lane runs along
    aisle_every: int = 0  # aisle after every n lanes; 0 = no aisles
    aisle_w: float = 0.0  # aisle width [m]
    rotation: float = 0.0  # 0 = entry at the low end of each lane, 180 = at the high end
    min_dwell: float = 0.0  # minutes a part must age before it may leave (0 = no minimum)
    pick_rule: Literal["fifo", "oldest_ready", "lane_fifo", "lane_block"] = "fifo"
    lane_key: Literal["none", "product", "origin", "origin+product"] = "none"
    lane_close_after: float | None = None  # lane_block: close an open lane this many minutes after it opened

    SLOT: ClassVar[float] = 0.7  # default metres per parked part
    LANE_RULES: ClassVar[tuple[str, ...]] = ("lane_fifo", "lane_block")

    @model_validator(mode="after")
    def _check_places(self) -> WipArea:
        if self.slot_w <= 0 or self.slot_h <= 0 or self.gap < 0 or self.aisle_w < 0:
            raise ValueError(f"WIP area {self.id}: slot_w / slot_h > 0, gap / aisle_w >= 0 needed")
        if self.levels < 1 or self.aisle_every < 0:
            raise ValueError(f"WIP area {self.id}: levels >= 1 and aisle_every >= 0 needed")
        if self.rotation % 360 not in (0, 180):
            raise ValueError(f"WIP area {self.id}: rotation must be 0 or 180")
        if self.min_dwell < 0 or (self.lane_close_after is not None and self.lane_close_after <= 0):
            raise ValueError(f"WIP area {self.id}: min_dwell >= 0 and lane_close_after > 0 needed")
        return self

    @property
    def ruled(self) -> bool:
        """Parts are picked by the area's rule (dwell, lanes, top first) instead of arrival order."""
        return self.min_dwell > 0 or self.pick_rule != "fifo" or self.lane_key != "none" or self.levels > 1

    @property
    def uses_lanes(self) -> bool:
        """Places are given lane by lane (a lane holds one key at a time)."""
        return self.pick_rule in self.LANE_RULES or self.lane_key != "none"

    def grid(self) -> tuple[int, int]:
        """(lanes, places per lane) that fit in the rectangle."""
        along_x = self.lane_dir == "x"
        across, along = (self.h, self.w) if along_x else (self.w, self.h)
        s_across, s_along = (self.slot_h, self.slot_w) if along_x else (self.slot_w, self.slot_h)
        lanes = _fit(across, s_across, self.gap, self.aisle_every, self.aisle_w)
        return lanes, _fit(along, s_along, self.gap, 0, 0.0)

    def floor_places(self) -> list[Place]:
        """Every ground place (level 1) in fill order; never repeats a position."""
        lanes, deep = self.grid()
        along_x = self.lane_dir == "x"
        across, along = (self.h, self.w) if along_x else (self.w, self.h)
        o_across, o_along = (self.y, self.x) if along_x else (self.x, self.y)
        n_aisles = (lanes - 1) // self.aisle_every if self.aisle_every else 0
        c_across = (across - n_aisles * self.aisle_w) / lanes
        c_along = along / deep
        flip = self.rotation % 360 == 180
        out = []
        for j in range(lanes):
            jj = lanes - 1 - j if flip else j
            a = o_across + (jj + 0.5) * c_across
            if self.aisle_every:
                a += (jj // self.aisle_every) * self.aisle_w
            for i in range(deep):
                ii = deep - 1 - i if flip else i
                b = o_along + (ii + 0.5) * c_along
                out.append(Place(b, a, 1, j + 1, i + 1) if along_x else Place(a, b, 1, j + 1, i + 1))
        return out

    def aisles(self) -> list[tuple[float, float, float, float]]:
        """Aisle stripes (x, y, w, h) between lane groups (for drawing)."""
        lanes, _ = self.grid()
        if not self.aisle_every or not self.aisle_w:
            return []
        along_x = self.lane_dir == "x"
        across = self.h if along_x else self.w
        n_aisles = (lanes - 1) // self.aisle_every
        c = (across - n_aisles * self.aisle_w) / lanes
        o = self.y if along_x else self.x
        out = []
        for k in range(1, n_aisles + 1):
            s = o + k * self.aisle_every * c + (k - 1) * self.aisle_w
            out.append((self.x, s, self.w, self.aisle_w) if along_x else (s, self.y, self.aisle_w, self.h))
        return out

    def places(self) -> list[Place]:
        """All usable places (floor x levels, bottom level first on each place) in fill order,
        cut to `capacity`. Each (x, y, level) appears once."""
        pts = [p._replace(level=k) for p in self.floor_places() for k in range(1, self.levels + 1)]
        return pts[: self.size()]

    def slots(self) -> list[tuple[float, float, int]]:
        """(x, y, level) of every usable place, in fill order, no repeats."""
        return [(p.x, p.y, p.level) for p in self.places()]

    def room(self) -> int:
        """Places x levels that physically fit."""
        lanes, deep = self.grid()
        return lanes * deep * self.levels

    def size(self) -> int:
        """Capacity in parts: `capacity` (cut to the room) or the room."""
        if self.capacity:
            return min(self.capacity, self.room())
        return self.room()

    def floor_m2(self) -> float:
        return self.w * self.h


class Conveyor(BaseModel):
    """A belt from one station to another. Stations: a machine id, "SOURCE" or "SINK".

    A part going from `start` to `end` rides the belt (at `speed`) instead of being carried.
    `points` is the belt polyline; empty = straight from the start station's point to the end's.
    `capacity` None = unlimited parts on the belt at once; otherwise upstream blocks when full.
    """

    id: str
    start: str
    end: str
    speed: float = 15.0  # m/min
    capacity: int | None = None
    points: list[tuple[float, float]] = Field(default_factory=list)
    width: float = 0.6  # visual only


class Layout(BaseModel):
    width: float = 40.0
    height: float = 25.0
    cell: float = 0.5  # grid resolution for path finding
    obstacles: list[Rect] = Field(default_factory=list)  # walls, pillars, no-go zones
    wip_areas: list[WipArea] = Field(default_factory=list)
    conveyors: list[Conveyor] = Field(default_factory=list)


class MachineType(BaseModel):
    id: str
    w: float = 2.0
    h: float = 1.5
    color: str = "#5b8def"
    height: float = 1.2  # visual height in metres (2.5D view only)
    cost_hour: float = 0.0  # cost per machine and available hour (0 = not costed)


DAY = 1440.0  # minutes


class Calendar(BaseModel):
    """Working time of people, vehicles or machines. Time 0 is Monday 00:00.

    `shifts`: (start, end) in minutes from midnight; an end past 1440 (or below the start in Excel) runs
    into the next day (night shift). No shifts = all day. `days`: working days per week (Monday on);
    a shift belongs to the day it starts. `breaks`: (start, minutes) from midnight, taken every day
    they fall inside working time (a night-shift break may be after midnight, e.g. 02:00 = 120).
    `stagger`: the k-th member of a pool takes each break k x its length later, so not all are away at
    once. A member finishes the task it is on before going off (non-preemptive); a break then lasts its
    full length, off-shift time ends at the next shift start."""

    id: str
    shifts: list[tuple[float, float]] = Field(default_factory=list)
    breaks: list[tuple[float, float]] = Field(default_factory=list)
    days: int = 7
    stagger: bool = False

    @model_validator(mode="after")
    def _check(self) -> Calendar:
        if not 1 <= self.days <= 7:
            raise ValueError(f"Calendar {self.id}: days must be 1..7")
        for a, b in self.shifts:
            if not (0 <= a < DAY and a < b <= a + DAY):
                raise ValueError(f"Calendar {self.id}: shift ({a:g}, {b:g}) needs 0 <= start < 1440 and "
                                 "start < end <= start + 1440")
        for a, d in self.breaks:
            if not (0 <= a < DAY and d > 0):
                raise ValueError(f"Calendar {self.id}: break ({a:g}, {d:g}) needs 0 <= start < 1440 and minutes > 0")
        return self

    def on_intervals(self, horizon: float) -> list[tuple[float, float]]:
        """Working time (shifts on working days, merged) within [0, horizon]; breaks not removed."""
        if not self.shifts and self.days == 7:
            return [(0.0, horizon)]
        raw = []
        for d in range(-1, int(horizon // DAY) + 1):
            if d % 7 >= self.days:
                continue
            for a, b in self.shifts or [(0.0, DAY)]:
                raw.append((d * DAY + a, d * DAY + b))
        return _merge([(max(0.0, a), min(horizon, b)) for a, b in sorted(raw) if b > 0 and a < horizon])

    def off_intervals(self, horizon: float, k: int = 0) -> list[tuple[float, float, str]]:
        """Scheduled time away for the k-th member: (start, end, "shift" | "break"), sorted."""
        on = self.on_intervals(horizon)
        out, t = [], 0.0
        for a, b in on:
            if a > t:
                out.append((t, a, "shift"))
            t = b
        if t < horizon:
            out.append((t, horizon, "shift"))
        for d in range(-1, int(horizon // DAY) + 1):
            for a, dur in self.breaks:
                s0 = d * DAY + a + (k * dur if self.stagger else 0.0)
                s1 = s0 + dur
                if s1 <= 0 or s0 >= horizon:
                    continue
                if any(x < s1 and s0 < y for x, y in on):  # only inside working time
                    out.append((max(0.0, s0), min(horizon, s1), "break"))
        out.sort()
        res: list[tuple[float, float, str]] = []
        for a, b, why in out:  # a break running into off-shift time merges into it
            if res and a < res[-1][1]:
                pa, pb, pw = res[-1]
                res[-1] = (pa, max(pb, b), "shift" if "shift" in (pw, why) else "break")
            else:
                res.append((a, b, why))
        return [x for x in res if x[1] > x[0]]

    def available(self, horizon: float, k: int = 0) -> float:
        """Scheduled working minutes of the k-th member in [0, horizon]."""
        return horizon - sum(b - a for a, b, _ in self.off_intervals(horizon, k))


def hhmm(m: float) -> str:
    m = round(m) % int(DAY)
    return f"{m // 60:02d}:{m % 60:02d}"


def _minutes(t: str) -> float:
    t = t.strip()
    if ":" in t:
        h, mm = t.split(":", 1)
        return int(h) * 60 + float(mm)
    return float(t) * 60  # plain number = hours


def shifts_to_text(shifts: list[tuple[float, float]]) -> str:
    return "; ".join(f"{hhmm(a)}-{hhmm(b)}" for a, b in shifts)


def shifts_from_text(text: str) -> list[tuple[float, float]]:
    """'06:00-14:00; 22:00-06:00' -> [(360, 840), (1320, 1800)] (an end at or before the start = next day)."""
    out = []
    for part in str(text or "").replace(",", ";").split(";"):
        if part.strip():
            a, b = (_minutes(x) for x in part.split("-", 1))
            out.append((a, b + DAY if b <= a else b))
    return out


def breaks_to_text(breaks: list[tuple[float, float]]) -> str:
    return "; ".join(f"{hhmm(a)}/{d:g}" for a, d in breaks)


def breaks_from_text(text: str) -> list[tuple[float, float]]:
    """'10:00/15; 12:00/30' -> [(600, 15), (720, 30)] (start / minutes)."""
    out = []
    for part in str(text or "").replace(",", ";").split(";"):
        if part.strip():
            a, d = part.split("/", 1)
            out.append((_minutes(a), float(d)))
    return out


def _merge(iv: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in iv:
        if b <= a:
            continue
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


class CampaignItem(BaseModel):
    """One step of a generator machine's product plan; the plan repeats. `duration` = minutes on the
    plan clock (the changeover into the item is part of it), `count` = parts to make; neither = this
    product from then on (last item only)."""

    product: str
    duration: float | None = None
    count: int | None = None


class Machine(BaseModel):
    """A station. A `generator` machine waits for no input: it fills one part after the other
    (processing time = fill time) of the product its `campaign` names - the first routing step of
    that product - and puts each full part on one of its `output_slots` pallet places (the one being
    filled included). With every place taken it stands `blocked` until a part is picked up.
    `setup_time` is its changeover time when the campaign switches product. `start_offset` moves the
    plan later (the first item runs that much longer) so lines do not all change at once."""

    id: str
    type: str
    x: float  # centre
    y: float
    rotation: float = 0.0  # degrees
    process_time: dict[str, Dist] = Field(default_factory=dict)  # product id -> time
    default_time: Dist | None = None
    setup_time: Dist | None = None  # applied when product changes (a generator: changeover between campaign items)
    mtbf: Dist | None = None  # operating time between failures
    mttr: Dist | None = None  # repair time
    capacity: int = 1
    queue_capacity: int | None = None  # input buffer slots (waiting + in transit); None = unlimited
    generator: bool = False  # makes parts on its own (step 1 of their routing); takes no input
    output_slots: int | None = None  # generator: pallet places at its output incl. the one filling; None = unlimited
    campaign: list[CampaignItem] = Field(default_factory=list)  # generator: product plan (repeats); empty = its product
    start_offset: float = 0.0  # generator: the plan starts this many minutes late (its first item runs longer)
    calendar: str | None = None  # working time (Calendar id); None = always on
    rate_attr: str | None = None  # times are rates in this product attribute per minute (time = amount / rate)
    scrap_bin: str | None = None  # "kg/50" = its scrap goes into a bin that is full at 50 kg
    scrap_product: str | None = None  # product a full bin becomes (its routing, e.g. a scrap processing station, and exit)
    preempt: bool = False  # a failure interrupts the running job (it resumes after the repair)
    pm_every: float | None = None  # planned maintenance every this many minutes (clock time); None = none
    pm_time: float = 0.0  # minutes one planned maintenance takes (the running job is finished first)
    setup_scrap: dict[str, float] = Field(default_factory=dict)  # amounts lost at each setup / changeover

    @model_validator(mode="after")
    def _check_generator(self) -> Machine:
        if self.output_slots is not None and self.output_slots < 1:
            raise ValueError(f"Machine {self.id}: output_slots must be >= 1 (or empty = unlimited)")
        if self.start_offset < 0:
            raise ValueError(f"Machine {self.id}: start_offset must be >= 0")
        if self.scrap_bin is not None and self.bin_size is None:
            raise ValueError(f"Machine {self.id}: scrap_bin must look like 'kg/50' (attribute / amount > 0)")
        if (self.scrap_bin is None) != (self.scrap_product is None):
            raise ValueError(f"Machine {self.id}: a scrap bin needs both its size (scrap_bin) and the product a "
                             "full bin becomes (scrap_product)")
        if any(v < 0 for v in self.setup_scrap.values()):
            raise ValueError(f"Machine {self.id}: setup_scrap amounts must be >= 0")
        if self.pm_every is not None and not 0 < self.pm_time < self.pm_every:
            raise ValueError(f"Machine {self.id}: planned maintenance needs 0 < pm_time < pm_every")
        if self.preempt and self.generator:
            raise ValueError(f"Machine {self.id}: interrupting failures (preempt) are not supported on generators")
        for k, it in enumerate(self.campaign, 1):
            if it.duration is not None and it.count is not None:
                raise ValueError(f"Machine {self.id}: campaign item {k} ({it.product}) has both a duration and a count")
            if (it.duration is not None and it.duration <= 0) or (it.count is not None and it.count < 1):
                raise ValueError(f"Machine {self.id}: campaign item {k} ({it.product}) needs duration > 0 / count >= 1")
            if it.duration is None and it.count is None and k < len(self.campaign):
                raise ValueError(f"Machine {self.id}: campaign item {k} ({it.product}) has no duration or count, "
                                 "so only the last item may (it runs on for ever)")
        return self

    @property
    def bin_size(self) -> tuple[str, float] | None:
        """(attribute, amount at which the bin is full) from `scrap_bin`, or None."""
        return _per(self.scrap_bin)

    def time_for(self, product: str) -> Dist:
        d = self.process_time.get(product, self.default_time)
        if d is None:
            raise ValueError(f"Machine {self.id} has no time for product {product}")
        return d


class Buffer(BaseModel):
    id: str
    x: float
    y: float
    capacity: int = 999


class WorkerPool(BaseModel):
    """People. `skill` (and the extra `skills`) say which operations they can do and which vehicles
    they may drive (a mover pool's `driver_skill`, e.g. a forklift licence)."""

    id: str
    skill: str
    count: int = 1
    speed: float = 60.0  # m/min (~1 m/s)
    home_x: float = 1.0
    home_y: float = 1.0
    skills: list[str] = Field(default_factory=list)  # extra skills / licences besides `skill`
    calendar: str | None = None  # working time (Calendar id); None = always on
    cost_hour: float = 0.0  # cost per person and available hour

    @property
    def all_skills(self) -> list[str]:
        return list(dict.fromkeys([self.skill, *self.skills]))


class MoverPool(BaseModel):
    """Material handlers, forklifts or pallet trucks that carry transfer batches between stations.

    `speed_empty` = travel speed without load (None = `speed`); `handling` = load + unload
    minutes per trip (a transport rule's own `handling` > 0 replaces it on that leg); `stack_time` =
    extra minutes for each pallet put on an upper level of a WIP-area place; `can_stack` = False (pallet
    truck) puts pallets only on empty floor places. `driver_skill`: the vehicle needs a driver - a
    worker with this skill (WorkerPool.skill / skills); a driver may leave one vehicle and take another."""

    id: str
    kind: Literal["handler", "forklift", "pallet_truck"] = "handler"
    count: int = 1
    speed: float = 60.0  # m/min (walking ~60, forklift ~100), loaded
    capacity: int | None = None  # parts per trip; None = the whole batch
    home_x: float = 1.0
    home_y: float = 1.0
    speed_empty: float | None = None  # m/min without load; None = speed
    handling: float = 0.0  # load + unload minutes per trip (a rule's handling > 0 wins)
    stack_time: float = 0.0  # extra minutes per pallet put on an upper level
    can_stack: bool = True  # False = only empty floor places (no stacking)
    driver_skill: str | None = None  # None = drives itself (no separate driver)
    calendar: str | None = None  # working time of the vehicles (Calendar id); None = always on
    cost_hour: float = 0.0  # cost per vehicle / handler and available hour

    @property
    def empty_speed(self) -> float:
        return self.speed_empty if self.speed_empty else self.speed


MOVER_SELF = "SELF"  # parts move on their own (part_speed / conveyor) - the default without rules
MOVER_OPERATOR = "OPERATOR"  # the operator of the sending machine carries; the machine stops meanwhile


class TransportRule(BaseModel):
    """How parts travel from `start` to the next station of type `end`.

    start: machine id, machine type, SOURCE or * ;  end: machine type, SINK or *.
    The most specific matching rule wins (id > type > *). Parts are collected beside the
    sending station until `batch` parts are there (or `max_wait` minutes passed since the
    first one), then one mover from the `movers` mix carries them. `time` (measured loaded
    trip time) overrides distance / speed; `handling` = load + unload minutes per trip.
    """

    start: str = "*"
    end: str = "*"
    batch: int = 1
    max_wait: float | None = None
    movers: dict[str, float] = Field(default_factory=lambda: {MOVER_SELF: 1.0})  # mover -> share (weight)
    time: Dist | None = None
    handling: float = 0.0
    priority: int = 0  # higher = served first by the movers
    mode: Literal["share", "first_free"] = "share"  # share = draw a mover by shares; first_free = first free vehicle

    @property
    def managed(self) -> bool:
        """False = behaves exactly like having no rule (parts move one by one on their own)."""
        return self.batch > 1 or self.time is not None or self.handling > 0 or set(self.movers) != {MOVER_SELF}

    @property
    def tasked(self) -> bool:
        """Uses the task queue (priority or first-free choice)."""
        return self.priority != 0 or self.mode != "share"


class Operation(BaseModel):
    machine_type: str
    skill: str | None = None  # worker skill needed during the operation
    scrap_rate: float = 0.0  # share of the part's amounts (Product.attrs) lost as scrap at this step
    # after this step a share of the parts goes to another step (1-based) instead of the next one:
    # an earlier step (or this one) = rework, a later one = skip. {3: 0.1} = 10 % go to step 3.
    goto: dict[int, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_scrap(self) -> Operation:
        if not 0 <= self.scrap_rate < 1:
            raise ValueError(f"Step on {self.machine_type}: scrap_rate must be in 0..1 (0.05 = 5 %)")
        if any(not 0 < v <= 1 for v in self.goto.values()) or sum(self.goto.values()) > 1 + 1e-9:
            raise ValueError(f"Step on {self.machine_type}: goto shares must be in 0..1 and add up to at most 1")
        return self


class Product(BaseModel):
    """A part type. With `components` it is *assembled*: routing[0] is the assembly operation,
    which consumes the bill of materials and creates `output_qty` new parts (1 -> N splits too).
    Components (any product, same or different, from any line) go to that station after their
    own routing; an empty routing means a purchased part that goes straight to assembly."""

    id: str
    routing: list[Operation] = Field(default_factory=list)
    color: str = "#f2a541"
    components: dict[str, int] = Field(default_factory=dict)  # bill of materials: product id -> qty per kit
    output_qty: int = 1  # parts created per kit (>1 = splitting)
    kit_buffer: int | None = None  # waiting room per component lane, in kits; None = unlimited
    attrs: dict[str, float] = Field(default_factory=dict)  # amounts per part, e.g. {"kg": 40.0, "m": 12.0}
    sink: str | None = None  # machine / WIP area id where its parts leave the system; None = the run's sink
    output_per: str | None = None  # split a kit by amount, "m/5" = one part per 5 m (last part: the rest)
    cost: float = 0.0  # material / purchase cost per part entering the system (assembled: via components)

    @model_validator(mode="after")
    def _check_amounts(self) -> Product:
        for k, v in self.attrs.items():
            if not k or v < 0:
                raise ValueError(f"Product {self.id}: attribute '{k}' needs a name and an amount >= 0")
        if self.output_per is not None:
            if self.split is None:
                raise ValueError(f"Product {self.id}: output_per must look like 'm/5' (attribute / amount > 0)")
            if self.output_qty != 1:
                raise ValueError(f"Product {self.id}: use output_qty or output_per, not both")
        return self

    @property
    def assembled(self) -> bool:
        return bool(self.components)

    @property
    def split(self) -> tuple[str, float] | None:
        """(attribute, amount per output part) from `output_per`, or None."""
        return _per(self.output_per)


def _per(text: str | None) -> tuple[str, float] | None:
    """'m/5' -> ("m", 5.0); None when empty or malformed (amount must be > 0)."""
    if not text or "/" not in text:
        return None
    attr, _, size = text.partition("/")
    try:
        v = float(size.strip().replace(",", "."))
    except ValueError:
        return None
    return (attr.strip(), v) if attr.strip() and v > 0 else None


def attrs_to_text(attrs: dict[str, float]) -> str:
    """{"kg": 40.0, "m": 12.0} -> 'kg=40; m=12'."""
    return "; ".join(f"{k}={v:g}" for k, v in attrs.items())


def goto_to_text(goto: dict[int, float]) -> str:
    """{1: 0.05, 4: 0.2} -> '1=0.05; 4=0.2' (M1 rework / branch targets)."""
    return "; ".join(f"{k}={v:g}" for k, v in goto.items())


def goto_from_text(text: str) -> dict[int, float]:
    """'1=0.05; 4=20%' -> {1: 0.05, 4: 0.2}; a share written with % is divided by 100."""
    out: dict[int, float] = {}
    for item in str(text or "").split(";"):
        if not item.strip():
            continue
        k, sep, v = item.replace(":", "=").partition("=")
        if not sep:
            raise ValueError(f"goto '{item.strip()}' must look like step=share")
        v = v.strip().replace(",", ".")
        out[int(float(k))] = float(v.rstrip("%")) / 100 if v.endswith("%") else float(v)
    return out


def attrs_from_text(text: str) -> dict[str, float]:
    """'kg=40; m=12' (or 'kg:40') -> {"kg": 40.0, "m": 12.0}."""
    out: dict[str, float] = {}
    for item in str(text or "").split(";"):
        if not item.strip():
            continue
        k, sep, v = item.replace(":", "=").partition("=")
        if not sep or not k.strip():
            raise ValueError(f"attribute '{item.strip()}' must look like name=amount")
        out[k.strip()] = float(v.strip().replace(",", "."))
    return out


class Supply(BaseModel):
    """A consumable (label rolls, glue, boxes ...) one machine uses up while it works. The machine keeps a
    stock; whenever stock + on order falls to `reorder_point`, one delivery of `unit_qty` is ordered: a part
    named `item` appears at the depot (`source_x/y`) and is carried to the machine by the transport rule whose
    start is `item` (vehicles, drivers, task priority as for any leg; no rule = it moves on its own). A job
    starts only when the stock covers its use; otherwise the machine waits (`starved`, reason supply)."""

    item: str
    machine: str
    use_per: float = 1.0  # amount used per part, or per unit of the part's `use_attr` amount
    use_attr: str | None = None  # attribute the use is counted on (e.g. m); None = per part
    unit_qty: float = 1.0  # amount one delivery brings
    reorder_point: float = 0.0  # order when stock + on order <= this
    initial: float | None = None  # stock at time 0; None = reorder_point + unit_qty
    source_x: float = 1.0  # depot
    source_y: float = 1.0

    @model_validator(mode="after")
    def _check(self) -> Supply:
        if self.use_per < 0 or self.unit_qty <= 0 or self.reorder_point < 0 or (self.initial or 0) < 0:
            raise ValueError(f"Supply {self.item} at {self.machine}: use_per >= 0, unit_qty > 0, reorder_point >= 0 "
                             "and initial >= 0")
        return self

    @property
    def start_stock(self) -> float:
        return self.reorder_point + self.unit_qty if self.initial is None else self.initial


class Arrival(BaseModel):
    product: str
    interarrival: Dist
    quantity: int | None = None  # None = unlimited within horizon
    source_x: float = 1.0
    source_y: float = 12.0
    # an arrival stream can be (a line of) an order: released from `start` on, due at `due`.
    # Several streams with the same order id form one order (e.g. two products).
    order: str | None = None
    start: float = 0.0  # minutes; the first part comes one inter-arrival time after it (const 0 = at once)
    due: float | None = None  # minutes; due time of the order (all its parts done)

    @model_validator(mode="after")
    def _check_order(self) -> Arrival:
        if self.start < 0:
            raise ValueError(f"Arrival {self.product}: start must be >= 0")
        if self.quantity is None and self.interarrival.kind == "const" and self.interarrival.a <= 0:
            raise ValueError(f"Arrival {self.product}: an inter-arrival time of 0 needs a quantity")
        if self.due is not None and self.order is None:
            raise ValueError(f"Arrival {self.product}: a due time needs an order id")
        if self.order is not None and self.quantity is None:
            raise ValueError(f"Arrival {self.product}: order {self.order} needs a quantity")
        return self


class RunSettings(BaseModel):
    horizon: float = 480.0  # minutes
    warmup: float = 0.0
    seed: int = 42
    replications: int = 1
    part_speed: float = 30.0  # m/min, material handling speed between stations
    operator_speed: float = 60.0  # m/min, machine operators carrying batches (TransportRule mover OPERATOR)
    sink_x: float = 39.0
    sink_y: float = 12.0
    diagonal_moves: bool = True  # False = paths only along x / y (forklift aisles), Manhattan distances
    dispatch: Literal["fifo", "nearest"] = "fifo"  # same-priority transport tasks: oldest first / nearest first
    wip_cost_hour: float = 0.0  # holding cost per part and hour in the system

    @model_validator(mode="after")
    def _check(self) -> "RunSettings":
        if self.horizon <= 0:
            raise ValueError("horizon must be > 0 minutes")
        if not 0 <= self.warmup < self.horizon:
            raise ValueError("warm-up must be >= 0 and shorter than the horizon")
        if self.replications < 1:
            raise ValueError("replications must be >= 1")
        if self.part_speed <= 0 or self.operator_speed <= 0:
            raise ValueError("speeds must be > 0")
        if self.wip_cost_hour < 0:
            raise ValueError("WIP cost must be >= 0")
        return self


class Scenario(BaseModel):
    name: str = "scenario"
    layout: Layout = Field(default_factory=Layout)
    machine_types: list[MachineType] = Field(default_factory=list)
    machines: list[Machine] = Field(default_factory=list)
    buffers: list[Buffer] = Field(default_factory=list)
    workers: list[WorkerPool] = Field(default_factory=list)
    products: list[Product] = Field(default_factory=list)
    arrivals: list[Arrival] = Field(default_factory=list)
    movers: list[MoverPool] = Field(default_factory=list)  # material handlers / forklifts
    transport: list[TransportRule] = Field(default_factory=list)  # transfer batches and who moves them
    calendars: list[Calendar] = Field(default_factory=list)  # shifts and breaks
    supplies: list[Supply] = Field(default_factory=list)  # consumables delivered to machines
    run: RunSettings = Field(default_factory=RunSettings)

    @model_validator(mode="after")
    def _check_refs(self) -> "Scenario":
        types = {t.id for t in self.machine_types}
        for m in self.machines:
            if m.type not in types:
                raise ValueError(f"Machine {m.id}: unknown type {m.type}")
        skills = {s for w in self.workers for s in w.all_skills}
        prods = {p.id for p in self.products}
        for p in self.products:
            for op in p.routing:
                if op.machine_type not in types:
                    raise ValueError(f"Product {p.id}: unknown machine type {op.machine_type}")
                if op.skill and op.skill not in skills:
                    raise ValueError(f"Product {p.id}: no worker pool with skill {op.skill}")
        for a in self.arrivals:
            if a.product not in prods:
                raise ValueError(f"Arrival: unknown product {a.product}")
        self._check_bom(prods)
        self._check_transport(types)
        self._check_generators()
        cals = [c.id for c in self.calendars]
        if len(set(cals)) != len(cals):
            raise ValueError("Calendar ids must be unique")
        for kind, objs in (("Machine", self.machines), ("Worker pool", self.workers), ("Mover pool", self.movers)):
            for o in objs:
                if o.calendar is not None and o.calendar not in cals:
                    raise ValueError(f"{kind} {o.id}: unknown calendar {o.calendar}")
        mids = {m.id for m in self.machines}
        areas = {a.id for a in self.layout.wip_areas}
        for m in self.machines:
            if m.scrap_product is not None and m.scrap_product not in prods:
                raise ValueError(f"Machine {m.id}: unknown scrap_product {m.scrap_product}")
            if m.scrap_product is not None and next(p for p in self.products if p.id == m.scrap_product).assembled:
                raise ValueError(f"Machine {m.id}: scrap_product {m.scrap_product} cannot be an assembled product")
        for p in self.products:
            if p.sink is not None and p.sink not in mids | areas:
                raise ValueError(f"Product {p.id}: sink {p.sink} is no machine or WIP area")
        pairs = [(s_.item, s_.machine) for s_ in self.supplies]
        if len(set(pairs)) != len(pairs):
            raise ValueError("Supplies: each item is listed once per machine")
        for s_ in self.supplies:
            if s_.machine not in mids:
                raise ValueError(f"Supply {s_.item}: unknown machine {s_.machine}")
            if s_.item in mids | types | prods | {"SOURCE", "SINK", "*"}:
                raise ValueError(f"Supply {s_.item}: the item name is already a machine, type or product")
        gens = {m.id for m in self.machines if m.generator}
        for ar in self.layout.wip_areas:
            for mid in ar.machines:
                if mid not in mids:
                    raise ValueError(f"WIP area {ar.id}: unknown machine {mid}")
                if mid in gens:
                    raise ValueError(f"WIP area {ar.id}: {mid} is a generator machine and takes no input")
        stations = mids | {"SOURCE", "SINK"}
        for c in self.layout.conveyors:
            for end in (c.start, c.end):
                if end not in stations:
                    raise ValueError(f"Conveyor {c.id}: unknown station {end} (machine id, SOURCE or SINK)")
            if c.speed <= 0:
                raise ValueError(f"Conveyor {c.id}: speed must be > 0")
        return self

    def _check_bom(self, prods: set[str]) -> None:
        parent: dict[str, str] = {}
        arriving = {a.product for a in self.arrivals}
        for p in self.products:
            if not p.assembled:
                if p.output_qty != 1 or p.kit_buffer is not None:
                    raise ValueError(f"Product {p.id}: output_qty / kit_buffer need a bill of materials (components)")
                continue
            if not p.routing:
                raise ValueError(f"Product {p.id}: assembled product needs a routing; step 1 is the assembly")
            if p.id in arriving:
                raise ValueError(f"Product {p.id}: assembled products are created at assembly, remove its arrivals")
            if p.output_qty < 1:
                raise ValueError(f"Product {p.id}: output_qty must be >= 1")
            if p.kit_buffer is not None and p.kit_buffer < 1:
                raise ValueError(f"Product {p.id}: kit_buffer must be >= 1 (or empty = unlimited)")
            for c, q in p.components.items():
                if c not in prods:
                    raise ValueError(f"Product {p.id}: unknown component {c}")
                if c == p.id:
                    raise ValueError(f"Product {p.id}: cannot be its own component")
                if q < 1:
                    raise ValueError(f"Product {p.id}: quantity of {c} must be >= 1")
                if c in parent:
                    raise ValueError(f"Product {c} is a component of both {parent[c]} and {p.id} "
                                     "(a product can feed only one assembly)")
                parent[c] = p.id
        for start in parent:  # cycle check: follow parents
            seen, c = set(), start
            while c in parent:
                if c in seen:
                    raise ValueError(f"Bill of materials has a cycle through {c}")
                seen.add(c)
                c = parent[c]

    def _check_transport(self, types: set[str]) -> None:
        pools = [p.id for p in self.movers]
        if len(set(pools)) != len(pools):
            raise ValueError("Mover pool ids must be unique")
        skills = {s for w in self.workers for s in w.all_skills}
        for p in self.movers:
            if p.id in (MOVER_SELF, MOVER_OPERATOR) or p.id in {w.id for w in self.workers}:
                raise ValueError(f"Mover pool {p.id}: id is reserved or used by a worker pool")
            if p.count < 1 or p.speed <= 0 or (p.capacity is not None and p.capacity < 1):
                raise ValueError(f"Mover pool {p.id}: count >= 1, speed > 0 and capacity >= 1 needed")
            if (p.speed_empty is not None and p.speed_empty <= 0) or p.handling < 0 or p.stack_time < 0:
                raise ValueError(f"Mover pool {p.id}: speed_empty > 0, handling >= 0 and stack_time >= 0 needed")
            if p.driver_skill and p.driver_skill not in skills:
                raise ValueError(f"Mover pool {p.id}: no worker pool has the driver skill {p.driver_skill}")
        mids = {m.id for m in self.machines}
        starts = mids | types | {"SOURCE", "*"} | {s.item for s in self.supplies}
        ends = types | {"SINK", "*"}
        for i, r in enumerate(self.transport, 1):
            name = f"Transport rule {i} ({r.start} -> {r.end})"
            if r.start not in starts:
                raise ValueError(f"{name}: start must be a machine id, machine type, SOURCE, a supply item or *")
            if r.end not in ends:
                raise ValueError(f"{name}: end must be a machine type, SINK or *")
            if r.batch < 1 or (r.max_wait is not None and r.max_wait <= 0) or r.handling < 0:
                raise ValueError(f"{name}: batch >= 1, max_wait > 0 and handling >= 0 needed")
            if not r.movers:
                raise ValueError(f"{name}: needs at least one mover")
            for mv, w in r.movers.items():
                if mv not in (MOVER_SELF, MOVER_OPERATOR, *pools):
                    raise ValueError(f"{name}: unknown mover {mv} (SELF, OPERATOR or a mover pool id)")
                if w <= 0:
                    raise ValueError(f"{name}: share of {mv} must be > 0")
            if r.mode == "first_free" and any(mv in (MOVER_SELF, MOVER_OPERATOR) for mv in r.movers):
                raise ValueError(f"{name}: mode first_free picks among mover pools only (no SELF / OPERATOR)")

    def _check_generators(self) -> None:
        """Generators make the first step of their products; routings never send parts to them."""
        prods = {p.id: p for p in self.products}
        for m in self.machines:
            if not m.generator:
                continue
            if m.campaign:
                for it in m.campaign:
                    p = prods.get(it.product)
                    if p is None:
                        raise ValueError(f"Machine {m.id}: campaign names unknown product {it.product}")
                    if p.assembled or not p.routing or p.routing[0].machine_type != m.type:
                        raise ValueError(f"Machine {m.id}: campaign product {p.id} must be a non-assembled product "
                                         f"whose routing starts on type {m.type}")
            else:
                own = self.generator_products(m)
                if len(own) != 1:
                    found = ", ".join(own) or "none"
                    raise ValueError(f"Machine {m.id}: a generator without a campaign needs exactly one product whose "
                                     f"routing starts on type {m.type} (found: {found}) - give it a campaign")
        for p in self.products:
            self._check_goto(p)
            first = 0 if p.assembled else 1  # step 1 of a plain product may be made by a generator
            for k, op in enumerate(p.routing):
                if k >= first and self.generator_type(op.machine_type):
                    raise ValueError(f"Product {p.id}: step {k + 1} goes to type {op.machine_type}, whose machines "
                                     "are all generators (they take no input)")

    # --- convenience -------------------------------------------------
    def _check_goto(self, p: Product) -> None:
        """Rework / skip targets exist and never lead into an assembly or generator step 1."""
        n = len(p.routing)
        born_in = p.assembled or (n and self.generator_type(p.routing[0].machine_type))
        for k, op in enumerate(p.routing):
            if not op.goto:
                continue
            if k == 0 and born_in:
                raise ValueError(f"Product {p.id}: step 1 is its assembly / generator step and cannot send parts "
                                 "elsewhere (goto)")
            for to in op.goto:
                if not 1 <= to <= n:
                    raise ValueError(f"Product {p.id}: step {k + 1} goto step {to}, but the routing has {n} steps")
                if to == 1 and born_in:
                    raise ValueError(f"Product {p.id}: step {k + 1} cannot go back to step 1 (assembly / generator)")
                if to == k + 2:
                    raise ValueError(f"Product {p.id}: step {k + 1} goto step {to} is the normal next step")

    @property
    def orders(self) -> dict[str, list[Arrival]]:
        """Order id -> its arrival streams (order lines)."""
        out: dict[str, list[Arrival]] = {}
        for a in self.arrivals:
            if a.order:
                out.setdefault(a.order, []).append(a)
        return out

    @property
    def uses_tasks(self) -> bool:
        """Task queue on: drivers, priorities, first-free rules or nearest dispatch."""
        return (self.run.dispatch != "fifo" or any(p.driver_skill for p in self.movers)
                or any(r.tasked for r in self.transport))

    def calendar(self, cid: str | None) -> Calendar | None:
        return next((c for c in self.calendars if c.id == cid), None) if cid else None

    def generator_type(self, type_id: str) -> bool:
        """True when every machine of the type is a generator (there is at least one)."""
        ms = [m for m in self.machines if m.type == type_id]
        return bool(ms) and all(m.generator for m in ms)

    def attr_names(self, pid: str, _seen: frozenset = frozenset()) -> set[str]:
        """Attributes a part of product `pid` carries: its own, (assembled) its components', (a scrap bin
        product) those of the scrap that fills it."""
        p = next((p for p in self.products if p.id == pid), None)
        if p is None or pid in _seen:
            return set()
        seen = _seen | {pid}
        out = set(p.attrs).union(*(self.attr_names(c, seen) for c in p.components))
        for m in self.machines:
            if m.scrap_product == pid:
                out |= set(m.setup_scrap)
                for q in self.products:
                    if any(op.machine_type == m.type for op in q.routing):
                        out |= self.attr_names(q.id, seen)
        return out

    def _kit(self, p: Product) -> dict[str, float]:
        """Amounts in one kit of assembled `p`: its components' after their own steps' scrap."""
        kit: dict[str, float] = {}
        for c, q in p.components.items():
            cp = next((x for x in self.products if x.id == c), None)
            left = math.prod(1 - op.scrap_rate for op in cp.routing) if cp else 1.0
            for k, v in self.amounts_of(c).items():
                kit[k] = kit.get(k, 0.0) + v * q * left
        return kit

    def amounts_of(self, pid: str) -> dict[str, float]:
        """Typical amounts of one part of `pid` (assembled: the kit's amounts spread over its outputs)."""
        p = next((p for p in self.products if p.id == pid), None)
        if p is None or not p.assembled:
            return dict(p.attrs) if p else {}
        kit = self._kit(p)
        n = self.kits_out(p)
        return {**p.attrs, **{k: v / n for k, v in kit.items()}}

    def mean_time(self, m: Machine, pid: str) -> float:
        """Mean minutes per part of `pid` on `m` (a rate machine: amount / mean rate)."""
        d = m.time_for(pid).mean()
        if not m.rate_attr:
            return d
        return self.amounts_of(pid).get(m.rate_attr, 0.0) / d if d > 0 else 0.0

    def kits_out(self, p: Product) -> int:
        """Parts one kit of assembled product `p` makes (by amount with output_per)."""
        if p.split:
            return max(1, math.ceil(self._kit(p).get(p.split[0], 0.0) / p.split[1] - 1e-9))
        return p.output_qty

    def bin_machines(self, pid: str) -> list[str]:
        """Machines whose full scrap bins become parts of `pid`."""
        return [m.id for m in self.machines if m.scrap_product == pid]

    def generator_products(self, m: Machine) -> list[str]:
        """Products generator `m` makes: its campaign's, or every plain product starting on its type."""
        if m.campaign:
            return list(dict.fromkeys(it.product for it in m.campaign))
        return [p.id for p in self.products
                if not p.assembled and p.routing and p.routing[0].machine_type == m.type]

    def transport_rule(self, frm: str, to_type: str) -> TransportRule | None:
        """Most specific rule for a move from station `frm` (machine id or SOURCE) towards the
        next machine type `to_type` (or SINK)."""
        ftype = next((m.type for m in self.machines if m.id == frm), None)
        best, score = None, -1
        for r in self.transport:
            s1 = 2 if r.start == frm else 1 if ftype is not None and r.start == ftype else 0 if r.start == "*" else -1
            s2 = 1 if r.end == to_type else 0 if r.end == "*" else -1
            if s1 >= 0 and s2 >= 0 and s1 * 2 + s2 > score:
                best, score = r, s1 * 2 + s2
        return best

    def parent_of(self, product_id: str) -> "Product | None":
        """The assembled product that consumes `product_id`, if any."""
        return next((p for p in self.products if product_id in p.components), None)

    def area_for(self, machine_id: str) -> WipArea | None:
        return next((a for a in self.layout.wip_areas if machine_id in a.machines), None)

    def machine_type(self, type_id: str) -> MachineType:
        return next(t for t in self.machine_types if t.id == type_id)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(self.model_dump_json(indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "Scenario":
        return cls.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))
