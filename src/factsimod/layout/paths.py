"""Layout service: walkable grid + shortest paths.

Machines and obstacles block cells; each machine is reached through an
access point in front of it. Moving a machine in the editor -> call
`PathService(scenario)` again -> distances update -> re-run the simulation.

`path()` returns a polyline that never crosses a blocked cell: diagonal moves are only
allowed when both orthogonal neighbours are free (no corner cutting), and the grid path
is smoothed by line-of-sight checks so the animation follows clean straight legs.

Walls and machines can cut the floor into separate regions. `reachable()` says whether two
points share a region and `blockers()` names the walls / machines that close the way, so
validation can stop a run instead of letting parts pass through a wall.
"""
from __future__ import annotations

import math
from functools import lru_cache

import networkx as nx

from factsimod.layout.geometry import front, machine_rect, right
from factsimod.scenario.models import Conveyor, Scenario

Pt = tuple[float, float]
OUT_PITCH = 0.8  # metres between a generator's output pallet places (0.7 m pallet + 0.1 m)
OUT_PALLET = 0.7  # drawn size of an output pallet place


class PathService:
    def __init__(self, sc: Scenario) -> None:
        self.sc = sc
        L = sc.layout
        self.cell = L.cell
        self.nx_ = int(math.ceil(L.width / L.cell))
        self.ny_ = int(math.ceil(L.height / L.cell))
        blocked: set[tuple[int, int]] = set()
        rects = [(("obstacle", k), o.x, o.y, o.w, o.h) for k, o in enumerate(L.obstacles)]
        for m in sc.machines:
            x0, y0, x1, y1 = machine_rect(sc, m)
            rects.append((("machine", m.id), x0, y0, x1 - x0, y1 - y0))
        eps = 1e-9
        self.owners: list[tuple[tuple[str, str | int], set[tuple[int, int]]]] = []  # (ref, cells) per wall / machine
        for (ref, x, y, w, h) in rects:
            cells = set()
            for i in range(int(math.floor(x / self.cell + eps)), int(math.ceil((x + w) / self.cell - eps))):
                for j in range(int(math.floor(y / self.cell + eps)), int(math.ceil((y + h) / self.cell - eps))):
                    cells.add((i, j))
            blocked |= cells
            self.owners.append((ref, cells))
        self.blocked = blocked
        g = nx.grid_2d_graph(self.nx_, self.ny_)
        for _, _, d in g.edges(data=True):
            d["weight"] = 1.0
        self.ortho = not sc.run.diagonal_moves  # moves only along x / y (aisles)
        # diagonal moves only where both orthogonal neighbours are free (no cutting wall corners)
        for i in range(self.nx_ - 1 if not self.ortho else 0):
            for j in range(self.ny_ - 1):
                if (i + 1, j) not in blocked and (i, j + 1) not in blocked:
                    g.add_edge((i, j), (i + 1, j + 1), weight=math.sqrt(2))
                if (i, j) not in blocked and (i + 1, j + 1) not in blocked:
                    g.add_edge((i + 1, j), (i, j + 1), weight=math.sqrt(2))
        g.remove_nodes_from(blocked)
        self.g = g
        # connected free regions: two points are reachable from each other iff they share one
        self.region: dict[tuple[int, int], int] = {}
        for k, comp in enumerate(nx.connected_components(g)):
            for c in comp:
                self.region[c] = k
        self._dist = lru_cache(maxsize=None)(self._dist_uncached)
        self._path = lru_cache(maxsize=None)(self._path_uncached)
        self._region_of = lru_cache(maxsize=None)(self._region_uncached)

    # --- coordinates ---------------------------------------------------
    def to_cell(self, x: float, y: float) -> tuple[int, int]:
        c = (min(self.nx_ - 1, max(0, int(x / self.cell))), min(self.ny_ - 1, max(0, int(y / self.cell))))
        if c in self.g or not self.g:
            return c
        # nearest free cell
        return min(self.g.nodes, key=lambda n: (n[0] - c[0]) ** 2 + (n[1] - c[1]) ** 2)

    def to_xy(self, c: tuple[int, int]) -> Pt:
        return ((c[0] + 0.5) * self.cell, (c[1] + 0.5) * self.cell)

    def is_free(self, x: float, y: float) -> bool:
        i, j = int(x / self.cell), int(y / self.cell)
        return 0 <= i < self.nx_ and 0 <= j < self.ny_ and (i, j) not in self.blocked

    def access_point(self, machine_id: str) -> Pt:
        """Point just in front of the machine (south at rotation 0) where workers and parts arrive."""
        m = next(m for m in self.sc.machines if m.id == machine_id)
        t = self.sc.machine_type(m.type)
        fx, fy = front(m)
        d = t.h / 2 + self.cell
        return (m.x + fx * d, m.y + fy * d)

    def station_point(self, station: str, near: Pt | None = None) -> Pt:
        """Machine access point, the sink, a WIP area's centre (a product's own exit), or the source
        closest to `near`."""
        if station == "SINK":
            return (self.sc.run.sink_x, self.sc.run.sink_y)
        area = next((a for a in self.sc.layout.wip_areas if a.id == station), None)
        if area is not None:
            return (area.x + area.w / 2, area.y + area.h / 2)
        if station == "SOURCE":
            srcs = [(a.source_x, a.source_y) for a in self.sc.arrivals] or [(0.0, 0.0)]
            return min(srcs, key=lambda s: math.dist(s, near)) if near else srcs[0]
        return self.access_point(station)

    def pile_point(self, station: str, near: Pt) -> Pt:
        """Where finished parts are collected beside a machine before transport: right of its
        access point, or left / further out in front when a wall or machine stands there.
        The source pile is the arrival point itself."""
        m = next((m for m in self.sc.machines if m.id == station), None)
        if m is None:  # SOURCE, SINK, a supply depot
            return near
        t = self.sc.machine_type(m.type)
        L = self.sc.layout
        (fx, fy), (rx, ry) = front(m), right(m)
        a, b = t.w / 2 + 0.6, t.h / 2 + self.cell
        ap = self.access_point(station)

        def clamp(x: float, y: float) -> Pt:
            return (min(L.width - 0.3, max(0.3, x)), min(L.height - 0.3, max(0.3, y)))

        cands = [clamp(m.x + rx * a + fx * b, m.y + ry * a + fy * b),
                 clamp(m.x - rx * a + fx * b, m.y - ry * a + fy * b),
                 clamp(ap[0] + fx * 0.8, ap[1] + fy * 0.8)]
        for p in cands:
            if self.is_free(*p) and self.clear_line(ap, p):
                return p
        return cands[0]

    def output_places(self, machine_id: str, n: int) -> list[Pt]:
        """Centres of a generator's `n` output pallet places: a row starting at its pile point and
        running sideways away from the machine. Place 1 is where movers pick up."""
        m = next(m for m in self.sc.machines if m.id == machine_id)
        ap = self.access_point(machine_id)
        base = self.pile_point(machine_id, ap)
        rx, ry = right(m)
        sgn = -1.0 if (base[0] - ap[0]) * rx + (base[1] - ap[1]) * ry < -1e-6 else 1.0
        return [(base[0] + sgn * rx * OUT_PITCH * k, base[1] + sgn * ry * OUT_PITCH * k) for k in range(n)]

    def conveyor_points(self, c: Conveyor) -> list[Pt]:
        if len(c.points) >= 2:
            return [tuple(p) for p in c.points]
        return [self.station_point(c.start), self.station_point(c.end)]

    # --- distances -----------------------------------------------------
    def _dist_uncached(self, a: Pt, b: Pt) -> float:
        ca, cb = self.to_cell(*a), self.to_cell(*b)
        if ca == cb:
            return abs(a[0] - b[0]) + abs(a[1] - b[1]) if self.ortho else math.dist(a, b)
        try:
            return nx.astar_path_length(self.g, ca, cb, heuristic=self._h, weight="weight") * self.cell
        except nx.NetworkXNoPath:
            return math.dist(a, b) * 1.5  # cut off: validation stops such runs

    # --- regions -------------------------------------------------------
    def _region_uncached(self, p: Pt) -> int:
        return self.region.get(self.to_cell(*p), -1)

    def region_of(self, p: Pt) -> int:
        """Id of the free floor region around p (a blocked point counts as its nearest free cell)."""
        return self._region_of(_r(p))

    def reachable(self, a: Pt, b: Pt) -> bool:
        return self.region_of(a) == self.region_of(b)

    def blockers(self, a: Pt, b: Pt) -> list[tuple[str, str | int]]:
        """Walls (first) and machines that border both a's and b's region - the objects that
        close the way between them. Empty if a and b are connected."""
        ra, rb = self.region_of(a), self.region_of(b)
        if ra == rb:
            return []
        out = []
        for ref, cells in self.owners:
            seen = {self.region.get(n) for (i, j) in cells for n in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1))}
            if ra in seen and rb in seen:
                out.append(ref)
        return sorted(out, key=lambda r: r[0] != "obstacle")

    def distance(self, a: Pt, b: Pt) -> float:
        return self._dist(_r(a), _r(b))

    def path(self, a: Pt, b: Pt) -> list[Pt]:
        """Obstacle-free polyline from a to b (smoothed grid path)."""
        return list(self._path(_r(a), _r(b)))

    def _path_uncached(self, a: Pt, b: Pt) -> tuple[Pt, ...]:
        ca, cb = self.to_cell(*a), self.to_cell(*b)
        if ca == cb:
            return tuple(_axis_legs([a, b])) if self.ortho else (a, b)
        try:
            cells = nx.astar_path(self.g, ca, cb, heuristic=self._h, weight="weight")
        except nx.NetworkXNoPath:
            return (a, b)
        pts = [a] + [self.to_xy(c) for c in cells] + [b]
        return tuple(self._smooth_ortho(pts) if self.ortho else self._smooth(pts))

    def _h(self, u, v) -> float:
        """A* heuristic: straight line, or Manhattan when only x / y moves are allowed."""
        return abs(u[0] - v[0]) + abs(u[1] - v[1]) if self.ortho else math.dist(u, v)

    # --- smoothing -------------------------------------------------------
    def clear_line(self, p: Pt, q: Pt) -> bool:
        """True if the straight segment p-q (with a small margin) touches no blocked cell."""
        d = math.dist(p, q)
        n = max(2, int(d / (self.cell * 0.25)) + 1)
        r = self.cell * 0.2  # keep a little clearance from walls
        for k in range(n + 1):
            f = k / n
            x, y = p[0] + f * (q[0] - p[0]), p[1] + f * (q[1] - p[1])
            for ox, oy in ((0, 0), (r, r), (-r, r), (r, -r), (-r, -r)):
                i, j = int((x + ox) / self.cell), int((y + oy) / self.cell)
                if (i, j) in self.blocked:
                    return False
        return True

    def _smooth(self, pts: list[Pt]) -> list[Pt]:
        """Greedy string pulling. Endpoints may sit on blocked cells (e.g. a source inside a
        wall), so the first and last legs keep their grid cell as an anchor."""
        if len(pts) <= 2:
            return pts
        out = [pts[0]]
        i = 1  # first grid cell centre is always kept as anchor
        out.append(pts[1])
        last = len(pts) - 2  # last grid cell centre
        while i < last:
            j = last
            while j > i + 1 and not self.clear_line(pts[i], pts[j]):
                j -= 1
            out.append(pts[j])
            i = j
        out.append(pts[-1])
        # drop anchors that are almost on top of the endpoints
        res = [out[0]]
        for p in out[1:]:
            if math.dist(p, res[-1]) > 1e-6:
                res.append(p)
        return res


    def _smooth_ortho(self, pts: list[Pt]) -> list[Pt]:
        """String pulling with L-shaped legs only (every segment parallel to x or y). Between two grid
        cells an L is never longer than the grid path, so the Manhattan length is kept; it only removes
        staircase turns. The first / last grid cells stay anchors (endpoints may sit on blocked cells)."""
        if len(pts) <= 2:
            return _axis_legs(pts)
        core = pts[1:-1]
        if self.is_free(*pts[0]):  # endpoints on free floor take part in the pulling (no detour via cell centres)
            core = [pts[0], *core]
        if self.is_free(*pts[-1]):
            core = [*core, pts[-1]]
        out = [core[0]]
        i = 0
        while i < len(core) - 1:
            j, corner = len(core) - 1, None
            while j > i + 1:
                p, q = core[i], core[j]
                corner = next((c for c in ((q[0], p[1]), (p[0], q[1]))
                               if self.clear_line(p, c) and self.clear_line(c, q)), None)
                if corner is not None:
                    break
                j -= 1
            if corner is None:
                j = i + 1
            else:
                out.append(corner)
            out.append(core[j])
            i = j
        return _axis_legs([pts[0], *out, pts[-1]])


def _axis_legs(pts: list[Pt]) -> list[Pt]:
    """Make every leg axis-parallel (an L-corner where a leg is diagonal) and drop repeated / collinear
    points."""
    out = [pts[0]]
    for q in pts[1:]:
        p = out[-1]
        if abs(p[0] - q[0]) > 1e-9 and abs(p[1] - q[1]) > 1e-9:
            out.append((q[0], p[1]))
        out.append(q)
    res = [out[0]]
    for q in out[1:]:
        if math.dist(q, res[-1]) <= 1e-9:
            continue
        if len(res) >= 2:
            a, b = res[-2], res[-1]
            if (abs(a[0] - b[0]) < 1e-9 and abs(b[0] - q[0]) < 1e-9) or (abs(a[1] - b[1]) < 1e-9 and abs(b[1] - q[1]) < 1e-9):
                res[-1] = q  # same line: extend
                continue
        res.append(q)
    return res


def _r(p: Pt) -> Pt:
    return (round(float(p[0]), 3), round(float(p[1]), 3))


def polyline_length(pts: list[Pt]) -> float:
    return sum(math.dist(pts[k], pts[k + 1]) for k in range(len(pts) - 1))
