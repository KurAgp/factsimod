"""File helpers for the app: the scenario folder, safe names, a blank scenario.

The app only opens and saves `.json` files inside one folder (the folder of the file it was
started with), so a URL like `/?scenario=../../etc/passwd` can never reach other files.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from factsimod.scenario.models import (
    Arrival,
    Dist,
    Layout,
    Machine,
    MachineType,
    MoverPool,
    Operation,
    Product,
    RunSettings,
    Scenario,
    TransportRule,
)

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,60}$")


def clean_name(name: str) -> str | None:
    """'my line' -> 'my line.json'; None if the name is not a safe file name."""
    name = (name or "").strip()
    if name.lower().endswith(".json"):
        name = name[:-5]
    if not _NAME.match(name) or ".." in name:
        return None
    return name + ".json"


def safe_stem(name: str) -> str:
    """A scenario name made safe for a download file name ('Line 2/a' -> 'Line_2_a')."""
    out = re.sub(r"[^A-Za-z0-9_.\-]+", "_", (name or "").strip()).strip("._")
    return out[:60] or "scenario"


def resolve(folder: Path, name: str) -> Path | None:
    """The scenario file `name` inside `folder`, or None if it is not a safe existing .json there."""
    if not name or "/" in name or "\\" in name:
        return None
    fn = clean_name(name)
    if fn is None:
        return None
    p = (folder / fn).resolve()
    if p.parent != folder.resolve() or not p.is_file():
        return None
    return p


def list_scenarios(folder: Path) -> list[dict]:
    """[{name, path, modified, size_kb}] of the .json files in `folder`, newest first."""
    out = []
    for p in folder.glob("*.json"):
        if p.name.startswith("."):  # autosave copies and other hidden files
            continue
        st = p.stat()
        out.append({"name": p.name, "path": p, "modified": datetime.fromtimestamp(st.st_mtime),
                    "size_kb": st.st_size / 1024})
    return sorted(out, key=lambda r: r["modified"], reverse=True)


def autosave_path(folder: Path, path: Path | None) -> Path:
    """Where unsaved edits of a scenario file (or of a new one) are kept: a hidden file beside it."""
    return folder / f".{path.stem if path else 'untitled'}.autosave.json"


def free_name(folder: Path, base: str) -> str:
    """'base', 'base-2', ... - the first that is not yet a file in `folder` (without .json)."""
    base = (base or "untitled").strip() or "untitled"
    if clean_name(base) is None:
        base = re.sub(r"[^A-Za-z0-9 _.\-]", "_", base).strip("._ ") or "untitled"
    name, n = base, 2
    while (folder / f"{name}.json").exists():
        name, n = f"{base}-{n}", n + 1
    return name


def blank_scenario() -> Scenario:
    """A small working model to start from: one machine, one product, IN and OUT."""
    return Scenario(
        name="untitled",
        layout=Layout(width=30, height=20),
        machine_types=[MachineType(id="M", w=2.0, h=1.5, color="#5b8def", height=1.2)],
        machines=[Machine(id="M-1", type="M", x=15, y=10, default_time=Dist(kind="exp", a=4.0))],
        products=[Product(id="A", routing=[Operation(machine_type="M")])],
        arrivals=[Arrival(product="A", interarrival=Dist(kind="exp", a=5.0), source_x=2, source_y=10)],
        run=RunSettings(horizon=480, sink_x=28, sink_y=10),
    )



# ------------------------------------------------------------------ starting points for "New"
def _line(name: str, types: list[tuple[str, str, Dist]], width: float = 36) -> Scenario:
    """A serial line: one machine per (type, colour, time), left to right, product A through all."""
    n = len(types)
    xs = [4 + (width - 8) * (k + 0.5) / n for k in range(n)]
    return Scenario(
        name=name, layout=Layout(width=width, height=16),
        machine_types=[MachineType(id=t, color=c) for t, c, _ in types],
        machines=[Machine(id=f"{t}-1", type=t, x=x, y=8, default_time=d) for (t, _, d), x in zip(types, xs)],
        products=[Product(id="A", routing=[Operation(machine_type=t) for t, _, _ in types])],
        arrivals=[Arrival(product="A", interarrival=Dist(kind="exp", a=5.0), source_x=1, source_y=8)],
        run=RunSettings(horizon=480, warmup=60, sink_x=width - 1, sink_y=8))


def serial_line() -> Scenario:
    return _line("serial line", [("CUT", "#5b8def", Dist(kind="uniform", a=3, b=4.5)),
                                 ("SEW", "#8e6bd8", Dist(kind="tri", a=3, b=4, c=6)),
                                 ("PACK", "#3fb68b", Dist(kind="const", a=3.5))])


def assembly_line() -> Scenario:
    """Panels are cut, labels are bought; 2 panels + 1 label are packed into a kit."""
    sc = _line("assembly line", [("CUT", "#5b8def", Dist(kind="uniform", a=1.5, b=2.5)),
                                 ("PACK", "#3fb68b", Dist(kind="const", a=4.0))])
    sc.products = [Product(id="PANEL", routing=[Operation(machine_type="CUT")]),
                   Product(id="LABEL", color="#4caf50"),
                   Product(id="KIT", color="#e91e63", routing=[Operation(machine_type="PACK")],
                           components={"PANEL": 2, "LABEL": 1})]
    sc.arrivals = [Arrival(product="PANEL", interarrival=Dist(kind="exp", a=2.5), source_x=1, source_y=8),
                   Arrival(product="LABEL", interarrival=Dist(kind="exp", a=5.0), source_x=1, source_y=4)]
    return Scenario.model_validate(sc.model_dump())


def transport_line() -> Scenario:
    """The serial line with a handler carrying batches of 5 between all stations."""
    sc = serial_line()
    sc.name = "line with transport"
    sc.movers = [MoverPool(id="H", kind="handler", count=1, home_x=sc.layout.width / 2, home_y=2)]
    sc.transport = [TransportRule(start="*", end="*", batch=5, movers={"H": 1.0})]
    return Scenario.model_validate(sc.model_dump())


TEMPLATES = {"blank": ("Blank - one machine", blank_scenario),
             "serial": ("Serial line - 3 stations", serial_line),
             "assembly": ("Assembly line - 2 panels + 1 label = 1 kit", assembly_line),
             "transport": ("Line with transport - a handler moves batches", transport_line)}
