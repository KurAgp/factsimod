"""Machine footprint geometry with rotation.

A machine type is `w` wide (local x) and `h` deep (local y). At rotation 0 the machine's
front - where workers and parts arrive - faces south (-y). `Machine.rotation` turns it
counter-clockwise (degrees, seen from above): 90 = front faces east, 180 = north, 270 = west.
Every module (paths, validation, engine, viewer) asks this file instead of using w / h directly,
so a rotated machine blocks, is reached and is drawn consistently.
"""
from __future__ import annotations

import math

from factsimod.scenario.models import Machine, MachineType, Scenario

_EXACT = {0: (1.0, 0.0), 90: (0.0, 1.0), 180: (-1.0, 0.0), 270: (0.0, -1.0)}


def _cs(deg: float) -> tuple[float, float]:
    d = deg % 360
    if d in _EXACT:
        return _EXACT[d]
    r = math.radians(d)
    return math.cos(r), math.sin(r)


def snap_rotation(deg: float) -> int:
    """Nearest multiple of 90 degrees in [0, 360)."""
    return round(deg / 90.0) * 90 % 360


def front(m: Machine) -> tuple[float, float]:
    """Unit vector from the machine centre towards its access side."""
    c, s = _cs(m.rotation)
    return (s, -c)


def right(m: Machine) -> tuple[float, float]:
    """Unit vector along the machine's local +x axis (its right-hand side seen from the front)."""
    c, s = _cs(m.rotation)
    return (c, s)


def footprint(t: MachineType, m: Machine) -> tuple[float, float]:
    """Width and depth of the axis-aligned box the (rotated) machine covers on the floor."""
    c, s = _cs(m.rotation)
    return abs(c) * t.w + abs(s) * t.h, abs(s) * t.w + abs(c) * t.h


def machine_rect(sc: Scenario, m: Machine) -> tuple[float, float, float, float]:
    """(x0, y0, x1, y1) of the floor area a machine blocks."""
    w, h = footprint(sc.machine_type(m.type), m)
    return (m.x - w / 2, m.y - h / 2, m.x + w / 2, m.y + h / 2)


def local_to_floor(m: Machine, lx: float, ly: float) -> tuple[float, float]:
    """Machine-local point (x right, y towards the back) to floor coordinates."""
    c, s = _cs(m.rotation)
    return (m.x + c * lx - s * ly, m.y + s * lx + c * ly)
