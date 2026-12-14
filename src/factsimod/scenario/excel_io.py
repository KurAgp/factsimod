"""Excel round trip for engineers.

One sheet per object; `FORMAT` below is the single definition of every sheet and column
(used for export, the template, the "Guide" sheet, the UI format dialog and import checks).
Distributions are written as columns `<prefix>_kind, <prefix>_a, <prefix>_b, <prefix>_c`.

- `export_excel(sc, path)`    – current scenario → styled workbook incl. Guide sheet.
- `write_template(path)`      – small worked example to start from.
- `import_excel(path, base)`  – tolerant reader: optional sheets/columns fall back to `base`
  or defaults; problems raise `ExcelFormatError` naming sheet, row and column.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from factsimod.scenario.models import (
    Arrival,
    Calendar,
    CampaignItem,
    Conveyor,
    Dist,
    Layout,
    Machine,
    MachineType,
    MoverPool,
    Operation,
    Product,
    Rect,
    RunSettings,
    Scenario,
    Supply,
    TransportRule,
    WipArea,
    WorkerPool,
    attrs_from_text,
    attrs_to_text,
    breaks_from_text,
    breaks_to_text,
    goto_from_text,
    goto_to_text,
    shifts_from_text,
    shifts_to_text,
)

KINDS = ["const", "exp", "uniform", "tri", "normal", "lognormal"]
PALETTE = ["#f2a541", "#4caf50", "#e91e63", "#00acc1", "#8d6e63", "#7e57c2", "#c0ca33"]


class ExcelFormatError(ValueError):
    """Workbook does not follow FORMAT; message names sheet / row / column."""


# ----------------------------------------------------------------- format definition
@dataclass(frozen=True)
class Col:
    name: str
    required: bool
    kind: str  # text | number | integer | dist-kind | color | list
    unit: str
    desc: str


def _dist_cols(prefix: str, what: str, required: bool) -> list[Col]:
    return [
        Col(f"{prefix}_kind", required, "dist-kind", "", f"{what}: distribution ({', '.join(KINDS)})"),
        Col(f"{prefix}_a", required, "number", "min", "const: value | exp: mean | uniform: low | tri: low | normal/lognormal: mean"),
        Col(f"{prefix}_b", False, "number", "min", "uniform: high | tri: mode | normal/lognormal: std"),
        Col(f"{prefix}_c", False, "number", "min", "tri: high"),
    ]


# sheet -> (required sheet?, purpose, columns)
FORMAT: dict[str, tuple[bool, str, list[Col]]] = {
    "Layout": (False, "Floor size (one row). Missing sheet = keep the layout from the app.", [
        Col("width", True, "number", "m", "Floor width (x direction)"),
        Col("height", True, "number", "m", "Floor depth (y direction)"),
        Col("cell", False, "number", "m", "Path-finding grid size, default 0.5"),
    ]),
    "MachineTypes": (True, "One row per kind of machine.", [
        Col("id", True, "text", "", "Unique type name, used in Machines.type and Routings.machine_type"),
        Col("w", False, "number", "m", "Footprint width, default 2.0"),
        Col("h", False, "number", "m", "Footprint depth, default 1.5"),
        Col("color", False, "color", "", "Hex colour like #5b8def"),
        Col("height", False, "number", "m", "Visual height in the 2.5D view, default 1.2"),
        Col("cost_hour", False, "number", "cost/h", "Cost per machine and available hour, default 0"),
    ]),
    "Machines": (True, "One row per physical machine.", [
        Col("id", True, "text", "", "Unique machine name"),
        Col("type", True, "text", "", "A MachineTypes.id"),
        Col("x", True, "number", "m", "Centre x"),
        Col("y", True, "number", "m", "Centre y"),
        Col("rotation", False, "number", "deg", "Turn counter-clockwise in 90° steps; 0 = front (access side) faces -y"),
        Col("capacity", False, "integer", "parts", "Parts processed at the same time, default 1"),
        Col("queue_capacity", False, "integer", "parts", "Input buffer slots; empty = unlimited"),
        *_dist_cols("time", "Processing time (all products unless ProcessTimes overrides)", True),
        *_dist_cols("setup", "Setup time when the product changes (optional)", False),
        *_dist_cols("mtbf", "Operating time between failures (optional, needs mttr)", False),
        *_dist_cols("mttr", "Repair time (optional, needs mtbf)", False),
        Col("generator", False, "text", "", "yes = makes step 1 of its products itself, takes no input "
                                            "(time = fill time, setup = changeover); empty = normal machine"),
        Col("output_slots", False, "integer", "places", "Generator: pallet places at its output incl. the one "
                                                        "filling; empty = unlimited (never blocked)"),
        Col("start_offset", False, "number", "min", "Generator: its campaign plan starts this much later, default 0"),
        Col("calendar", False, "text", "", "Working time: a Calendars.id; empty = always on"),
        Col("rate_attr", False, "text", "", "Empty = time_* is minutes per part. A product attribute (e.g. m) = "
                                            "time_* is a rate in that attribute per minute (minutes = amount / rate)"),
        Col("scrap_bin", False, "text", "", "Scrap bin: 'kg/50' = full at 50 kg; a full bin leaves as a part of "
                                            "scrap_product. Empty = scrap is only counted"),
        Col("scrap_product", False, "text", "", "Product a full bin becomes (its Routings, e.g. a scrap processing station, and its "
                                                "Products.sink); needs scrap_bin"),
        Col("setup_scrap", False, "text", "", "Amounts lost at each setup / changeover, e.g. 'kg=2'"),
        Col("preempt", False, "text", "", "yes = a failure stops the running job at once (it goes on after the "
                                          "repair); empty = the job is finished first"),
        Col("pm_every", False, "number", "min", "Planned maintenance every this many minutes; empty = none"),
        Col("pm_time", False, "number", "min", "Minutes one planned maintenance takes"),
    ]),
    "Calendars": (False, ("Shifts and breaks (time 0 = Monday 00:00). Missing sheet = keep the app's calendars; "
                          "Machines / Workers / Movers name one in their calendar column."), [
        Col("id", True, "text", "", "Unique calendar name"),
        Col("shifts", False, "text", "hh:mm", "'06:00-14:00; 14:00-22:00; 22:00-06:00' (end before start = next "
                                              "day); empty = all day"),
        Col("breaks", False, "text", "hh:mm/min", "'10:00/15; 12:00/30' = start / minutes, every working day"),
        Col("days", False, "integer", "days", "Working days per week from Monday, default 7"),
        Col("stagger", False, "text", "", "yes = the k-th person / vehicle takes each break k x its length later"),
    ]),
    "Campaigns": (False, ("Generator product plans, in order, repeating. Missing sheet = no campaigns (a generator "
                          "then makes the one product whose routing starts on its type)."), [
        Col("machine", True, "text", "", "A generator Machines.id"),
        Col("product", True, "text", "", "Product to make (its Routings step 1 is the generator's type)"),
        Col("duration", False, "number", "min", "Length on the plan clock, changeover included"),
        Col("count", False, "integer", "parts", "Or: parts to make. Neither = from then on (last row only)"),
    ]),
    "ProcessTimes": (False, "Optional per-product processing times; override Machines.time_*.", [
        Col("machine", True, "text", "", "A Machines.id"),
        Col("product", True, "text", "", "A product id"),
        *_dist_cols("time", "Processing time of this product on this machine", True),
    ]),
    "Products": (False, "Optional product list (colour in the animation). List purchased BOM parts here too.", [
        Col("id", True, "text", "", "Product id used in Routings, BOM and Arrivals"),
        Col("color", False, "color", "", "Hex colour of the part boxes"),
        Col("attrs", False, "text", "", "Amounts per part, e.g. 'kg=40; m=12' (rate machines, scrap, "
                                        "output in kg / m). Assembled products get their kit's amounts"),
        Col("sink", False, "text", "", "Machine or WipAreas id where its parts leave the system (e.g. a recycling "
                                       "area); empty = the Run sink"),
        Col("cost", False, "number", "cost", "Material / purchase cost per part entering, default 0"),
    ]),
    "Routings": (True, "One row per process step of each product.", [
        Col("product", True, "text", "", "Product id"),
        Col("step", True, "integer", "", "1, 2, 3 ... order of the operations"),
        Col("machine_type", True, "text", "", "A MachineTypes.id that performs the step"),
        Col("skill", False, "text", "", "Worker skill needed during the step (a Workers.skill); empty = none"),
        Col("scrap_rate", False, "number", "share", "Share of the part's amounts lost as scrap at this step "
                                                    "(0.05 = 5 %), default 0"),
        Col("goto", False, "text", "step=share", "Rework / branch after this step: '1=0.05; 4=0.2' = 5 % back to "
                                                 "step 1, 20 % on to step 4, the rest to the next step"),
    ]),
    "BOM": (False, ("Assembly / kitting / splitting: one row per component of an assembled product. The "
                    "product's Routings step 1 is the assembly machine. Missing sheet = no assembly."), [
        Col("product", True, "text", "", "Assembled product (created at assembly, needs no Arrivals row)"),
        Col("component", True, "text", "", "Product consumed (its own routing ends at the assembly; no "
                                           "Routings rows = purchased part going straight to assembly)"),
        Col("qty", True, "integer", "parts", "Parts of this component per kit (6 = six identical parts)"),
        Col("output_qty", False, "integer", "parts", "Parts created per kit, default 1 (>1 = splitting, e.g. 1 carton -> 6)"),
        Col("kit_buffer", False, "integer", "kits", "Waiting room per component, in kits; empty = unlimited. "
                                                    "A full lane blocks the feeding machine"),
        Col("output_per", False, "text", "", "Or split by amount: 'm/5' = one part per 5 m of the kit, the "
                                             "last one takes the rest (instead of output_qty)"),
    ]),
    "Workers": (False, "Worker pools. Missing sheet = keep the app's workers; empty sheet = no workers.", [
        Col("id", True, "text", "", "Pool name; workers are called <id>-1, <id>-2 ..."),
        Col("skill", True, "text", "", "Skill this pool provides"),
        Col("count", False, "integer", "persons", "Number of workers, default 1"),
        Col("speed", False, "number", "m/min", "Walking speed, default 60"),
        Col("home_x", False, "number", "m", "Start position x"),
        Col("home_y", False, "number", "m", "Start position y"),
        Col("skills", False, "list", "", "Extra skills / vehicle licences, comma separated (e.g. forklift, pallet_truck)"),
        Col("calendar", False, "text", "", "Working time: a Calendars.id; empty = always available"),
        Col("cost_hour", False, "number", "cost/h", "Cost per person and available hour, default 0"),
    ]),
    "Supplies": (False, ("Consumables a machine uses up (labels, glue, boxes ...), one row per item and machine. When "
                         "stock + on order falls to the reorder point a delivery goes from the depot to the machine "
                         "(Transport row with start = the item; none = it moves on its own). Missing sheet = keep "
                         "the app's supplies."), [
        Col("item", True, "text", "", "Consumable name (also the Transport.start of its deliveries)"),
        Col("machine", True, "text", "", "A Machines.id that uses it"),
        Col("use_per", False, "number", "units", "Amount used per part (or per unit of use_attr), default 1"),
        Col("use_attr", False, "text", "", "Count the use per this product amount (e.g. m -> 0.05 rolls per m); "
                                           "empty = per part"),
        Col("unit_qty", False, "number", "units", "Amount one delivery brings, default 1"),
        Col("reorder_point", False, "number", "units", "Order when stock + on order is this or less, default 0"),
        Col("initial", False, "number", "units", "Stock at the start; empty = reorder_point + unit_qty"),
        Col("source_x", True, "number", "m", "Depot x"),
        Col("source_y", True, "number", "m", "Depot y"),
    ]),
    "Arrivals": (True, "How parts enter the system (one row per stream).", [
        Col("product", True, "text", "", "Product id"),
        *_dist_cols("iat", "Inter-arrival time", True),
        Col("quantity", False, "integer", "parts", "Total parts; empty = unlimited within the horizon"),
        Col("source_x", False, "number", "m", "Where parts appear (x), default 1"),
        Col("source_y", False, "number", "m", "Where parts appear (y), default 12"),
        Col("order", False, "text", "", "Order id: rows with the same id form one order (needs quantity)"),
        Col("start", False, "number", "min", "Release time: the first part comes one inter-arrival time later "
                                             "(const 0 = all at once), default 0"),
        Col("due", False, "number", "min", "Due time of the order (all its parts done); needs order"),
    ]),
    "Run": (False, "Run settings (one row). Missing sheet = keep the app's settings.", [
        Col("horizon", True, "number", "min", "Simulated time"),
        Col("warmup", False, "number", "min", "Excluded from KPIs, default 0"),
        Col("seed", False, "integer", "", "Random seed, default 42"),
        Col("replications", False, "integer", "", "Runs for confidence intervals, default 1"),
        Col("part_speed", False, "number", "m/min", "Speed of parts moving on their own, default 30"),
        Col("operator_speed", False, "number", "m/min", "Walking speed of operators carrying batches, default 60"),
        Col("sink_x", False, "number", "m", "Exit point x"),
        Col("sink_y", False, "number", "m", "Exit point y"),
        Col("diagonal_moves", False, "text", "", "yes (default) / no = paths only along x and y (aisles)"),
        Col("dispatch", False, "text", "", "Same-priority transport tasks: fifo (default, oldest first) | nearest"),
        Col("wip_cost_hour", False, "number", "cost/h", "Holding cost per part and hour in the system, default 0"),
    ]),
    "Movers": (False, "Material handlers and forklifts (pools). Missing sheet = keep the app's movers.", [
        Col("id", True, "text", "", "Pool name used in Transport.movers; units are called <id>-1, <id>-2 ..."),
        Col("kind", False, "text", "", "handler, forklift or pallet_truck, default handler"),
        Col("count", False, "integer", "units", "Number of handlers / vehicles, default 1"),
        Col("speed", False, "number", "m/min", "Travel speed (loaded), default 60 (forklift ~100)"),
        Col("capacity", False, "integer", "parts", "Parts per trip; empty = the whole batch"),
        Col("home_x", False, "number", "m", "Start position x"),
        Col("home_y", False, "number", "m", "Start position y"),
        Col("speed_empty", False, "number", "m/min", "Travel speed without load; empty = speed"),
        Col("handling", False, "number", "min", "Load + unload per trip, default 0 (a Transport row's handling > 0 wins)"),
        Col("stack_time", False, "number", "min", "Extra time per pallet put on an upper level of a WIP area"),
        Col("can_stack", False, "text", "", "yes (default) / no = only empty floor places (pallet truck)"),
        Col("driver_skill", False, "text", "", "Needs a driver: a worker with this skill; empty = drives itself"),
        Col("calendar", False, "text", "", "Working time of the vehicles: a Calendars.id; empty = always available"),
        Col("cost_hour", False, "number", "cost/h", "Cost per vehicle / handler and available hour, default 0"),
    ]),
    "Transport": (False, ("Transfer batches and who moves them, one row per leg. Legs without a row: parts move "
                          "on their own. Missing sheet = keep the app's rules."), [
        Col("start", True, "text", "", "From: machine id, machine type, SOURCE or * (most specific row wins)"),
        Col("end", True, "text", "", "To: next machine type, SINK or *"),
        Col("batch", False, "integer", "parts", "Parts collected beside the machine before a move, default 1"),
        Col("max_wait", False, "number", "min", "Send a smaller batch after this time; empty = wait for a full batch"),
        Col("movers", False, "text", "", "Who moves it with shares, e.g. 'OPERATOR:60; FL:40'. SELF = parts "
                                          "move on their own, OPERATOR = sending machine's operator (machine stops)"),
        Col("handling", False, "number", "min", "Load + unload time per trip, default 0 (0 = the vehicle's own)"),
        *_dist_cols("time", "Measured loaded trip time (optional; replaces distance / speed)", False),
        Col("priority", False, "integer", "", "Higher = served first by the vehicles, default 0"),
        Col("mode", False, "text", "", "share (default: draw by shares) | first_free (first free vehicle of the "
                                        "listed pools)"),
    ]),
    "Obstacles": (False, "Walls, pillars, no-go zones (rectangles). Missing sheet = keep app's.", [
        Col("x", True, "number", "m", "Lower-left corner x"),
        Col("y", True, "number", "m", "Lower-left corner y"),
        Col("w", True, "number", "m", "Width"),
        Col("h", True, "number", "m", "Depth"),
    ]),
    "WipAreas": (False, "Staging zones where parts wait before machines. Missing sheet = keep app's.", [
        Col("id", True, "text", "", "Unique area name"),
        Col("x", True, "number", "m", "Lower-left corner x"),
        Col("y", True, "number", "m", "Lower-left corner y"),
        Col("w", True, "number", "m", "Width"),
        Col("h", True, "number", "m", "Depth"),
        Col("capacity", False, "integer", "parts", "Max parts; empty = places x levels that fit"),
        Col("machines", False, "list", "", "Machines it feeds, comma separated: CUT-1, CUT-2"),
        Col("color", False, "color", "", "Hex colour of the floor marking"),
        Col("slot_w", False, "number", "m", "Pallet size along x, default 0.7"),
        Col("slot_h", False, "number", "m", "Pallet size along y, default 0.7"),
        Col("gap", False, "number", "m", "Clearance between pallets, default 0"),
        Col("levels", False, "integer", "", "Pallets stacked on one place, default 1"),
        Col("lane_dir", False, "text", "", "Lanes run along x or y, default x"),
        Col("aisle_every", False, "integer", "lanes", "Aisle after every n lanes; empty / 0 = no aisles"),
        Col("aisle_w", False, "number", "m", "Aisle width, default 0"),
        Col("rotation", False, "number", "deg", "0 = lanes fill from the low end (entry at -x / -y), 180 = from the high end"),
        Col("min_dwell", False, "number", "min", "A part may leave only this long after it was made; default 0"),
        Col("pick_rule", False, "text", "", "fifo (default) | oldest_ready | lane_fifo | lane_block"),
        Col("lane_key", False, "text", "", "One lane holds one: none (default) | product | origin | origin+product"),
        Col("lane_close_after", False, "number", "min", "lane_block: close a lane this long after it opened; empty = when full"),
    ]),
    "Conveyors": (False, "Belts between stations. Missing sheet = keep app's.", [
        Col("id", True, "text", "", "Unique conveyor name"),
        Col("start", True, "text", "", "Machine id, SOURCE or SINK where parts get on"),
        Col("end", True, "text", "", "Machine id, SOURCE or SINK where parts get off"),
        Col("speed", False, "number", "m/min", "Belt speed, default 15"),
        Col("capacity", False, "integer", "parts", "Max parts on the belt; empty = unlimited"),
        Col("points", False, "list", "m", "Polyline 'x,y; x,y; ...'; empty = straight start→end"),
    ]),
}


def format_rows() -> list[dict]:
    """Flat description of every sheet/column (Guide sheet and UI dialog)."""
    rows = []
    for sheet, (req_sheet, purpose, cols) in FORMAT.items():
        for c in cols:
            rows.append({"sheet": sheet, "sheet required": "yes" if req_sheet else "optional",
                         "column": c.name, "required": "yes" if c.required else "", "type": c.kind,
                         "unit": c.unit, "description": c.desc, "sheet purpose": purpose})
    return rows


# ----------------------------------------------------------------- helpers
def _nan(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or (isinstance(v, str) and not v.strip())


def _d2cols(prefix: str, d: Dist | None) -> dict:
    if d is None:
        return {f"{prefix}_kind": None, f"{prefix}_a": None, f"{prefix}_b": None, f"{prefix}_c": None}
    return {f"{prefix}_kind": d.kind, f"{prefix}_a": d.a, f"{prefix}_b": d.b, f"{prefix}_c": d.c}


def _cols2d(row: dict, prefix: str) -> Dist | None:
    k = row.get(f"{prefix}_kind")
    if _nan(k):
        return None
    k = str(k).strip().lower()
    if k not in KINDS:
        raise ValueError(f"{prefix}_kind '{k}' is not one of {', '.join(KINDS)}")
    g = lambda n: None if _nan(row.get(f"{prefix}_{n}")) else float(row.get(f"{prefix}_{n}"))  # noqa: E731
    if g("a") is None:
        raise ValueError(f"{prefix}_a is required for kind '{k}'")
    return Dist(kind=k, a=g("a"), b=g("b"), c=g("c"))


def _pts2str(pts) -> str | None:
    return "; ".join(f"{x:g},{y:g}" for x, y in pts) if pts else None


def _str2pts(s) -> list[tuple[float, float]]:
    if _nan(s):
        return []
    out = []
    for part in str(s).split(";"):
        if part.strip():
            x, y = part.split(",")
            out.append((float(x), float(y)))
    return out


def _list(s) -> list[str]:
    return [] if _nan(s) else [p.strip() for p in str(s).split(",") if p.strip()]


def _int(v, default=None):
    return default if _nan(v) else int(float(v))


def _num(v, default=None):
    return default if _nan(v) else float(v)


def _yes(v) -> bool:
    return not _nan(v) and str(v).strip().lower() in ("yes", "y", "true", "1", "1.0", "x")


def _txt(v, default=None):
    if _nan(v):
        return default
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


# ----------------------------------------------------------------- export
def _frames(sc: Scenario) -> dict[str, pd.DataFrame]:
    L = sc.layout
    cols = {s: [c.name for c in FORMAT[s][2]] for s in FORMAT}
    df = lambda s, rows: pd.DataFrame(rows, columns=cols[s])  # noqa: E731
    return {
        "Layout": df("Layout", [{"width": L.width, "height": L.height, "cell": L.cell}]),
        "MachineTypes": df("MachineTypes", [t.model_dump() for t in sc.machine_types]),
        "Machines": df("Machines", [
            {"id": m.id, "type": m.type, "x": m.x, "y": m.y, "rotation": m.rotation, "capacity": m.capacity,
             "queue_capacity": m.queue_capacity, **_d2cols("time", m.default_time), **_d2cols("setup", m.setup_time),
             **_d2cols("mtbf", m.mtbf), **_d2cols("mttr", m.mttr), "generator": "yes" if m.generator else None,
             "output_slots": m.output_slots, "start_offset": m.start_offset or None, "calendar": m.calendar,
             "rate_attr": m.rate_attr, "scrap_bin": m.scrap_bin, "scrap_product": m.scrap_product,
             "setup_scrap": attrs_to_text(m.setup_scrap) or None, "preempt": "yes" if m.preempt else None,
             "pm_every": m.pm_every, "pm_time": m.pm_time or None}
            for m in sc.machines]),
        "Calendars": df("Calendars", [{"id": c.id, "shifts": shifts_to_text(c.shifts) or None,
                                       "breaks": breaks_to_text(c.breaks) or None, "days": c.days,
                                       "stagger": "yes" if c.stagger else None} for c in sc.calendars]),
        "Campaigns": df("Campaigns", [{"machine": m.id, **it.model_dump()} for m in sc.machines for it in m.campaign]),
        "ProcessTimes": df("ProcessTimes", [{"machine": m.id, "product": p, **_d2cols("time", d)}
                                            for m in sc.machines for p, d in m.process_time.items()]),
        "Products": df("Products", [{"id": p.id, "color": p.color, "attrs": attrs_to_text(p.attrs) or None,
                                     "sink": p.sink, "cost": p.cost or None} for p in sc.products]),
        "Routings": df("Routings", [{"product": p.id, "step": i + 1, "machine_type": op.machine_type, "skill": op.skill,
                                     "scrap_rate": op.scrap_rate or None, "goto": goto_to_text(op.goto) or None}
                                    for p in sc.products for i, op in enumerate(p.routing)]),
        "BOM": df("BOM", [{"product": p.id, "component": c, "qty": q,
                            "output_qty": p.output_qty if i == 0 else None,
                            "kit_buffer": p.kit_buffer if i == 0 else None,
                            "output_per": p.output_per if i == 0 else None}
                           for p in sc.products for i, (c, q) in enumerate(p.components.items())]),
        "Workers": df("Workers", [{**w.model_dump(), "skills": ", ".join(w.skills) or None} for w in sc.workers]),
        "Supplies": df("Supplies", [su.model_dump() for su in sc.supplies]),
        "Arrivals": df("Arrivals", [{"product": a.product, **_d2cols("iat", a.interarrival), "quantity": a.quantity,
                                     "source_x": a.source_x, "source_y": a.source_y, "order": a.order,
                                     "start": a.start or None, "due": a.due} for a in sc.arrivals]),
        "Run": df("Run", [{**sc.run.model_dump(), "diagonal_moves": "yes" if sc.run.diagonal_moves else "no"}]),
        "Movers": df("Movers", [{**m.model_dump(), "can_stack": "yes" if m.can_stack else "no"} for m in sc.movers]),
        "Transport": df("Transport", [{"start": r.start, "end": r.end, "batch": r.batch, "max_wait": r.max_wait,
                                       "movers": "; ".join(f"{k}:{v:g}" for k, v in r.movers.items()),
                                       "handling": r.handling, **_d2cols("time", r.time), "priority": r.priority,
                                       "mode": r.mode} for r in sc.transport]),
        "Obstacles": df("Obstacles", [o.model_dump() for o in L.obstacles]),
        "WipAreas": df("WipAreas", [{**a.model_dump(exclude={"machines"}), "machines": ", ".join(a.machines)}
                                    for a in L.wip_areas]),
        "Conveyors": df("Conveyors", [{**c.model_dump(exclude={"points", "width"}), "points": _pts2str(c.points)}
                                      for c in L.conveyors]),
    }


def export_excel(sc: Scenario, path: str | Path) -> None:
    frames = _frames(sc)
    with pd.ExcelWriter(path, engine="openpyxl") as xw:
        pd.DataFrame(format_rows()).to_excel(xw, sheet_name="Guide", index=False)
        for name, f in frames.items():
            f.to_excel(xw, sheet_name=name, index=False)
        _style(xw.book)


def _style(wb) -> None:
    """Header colours (orange = required), descriptions as header comments, kind dropdowns."""
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    req_fill, opt_fill = PatternFill("solid", fgColor="F6B26B"), PatternFill("solid", fgColor="CFE2F3")
    g = wb["Guide"]
    g.insert_rows(1, 3)
    g["A1"] = "factsimod – workbook format"
    g["A1"].font = Font(bold=True, size=14)
    g["A2"] = ("Orange header = required column, blue = optional. Units: metres, minutes, m/min. "
               "Sheets marked 'optional' may be deleted. Hover a header in any sheet for its description.")
    for c in g[4]:
        c.font, c.fill = Font(bold=True), opt_fill
    for col, w in zip("ABCDEFGH", (14, 14, 16, 10, 11, 8, 70, 60)):
        g.column_dimensions[col].width = w
    g.freeze_panes = "A5"
    for sheet, (_, purpose, cols) in FORMAT.items():
        ws = wb[sheet]
        ws.freeze_panes = "A2"
        for i, c in enumerate(cols, start=1):
            cell = ws.cell(row=1, column=i)
            cell.font = Font(bold=True)
            cell.fill = req_fill if c.required else opt_fill
            cell.alignment = Alignment(horizontal="center")
            cell.comment = Comment(f"{c.desc}" + (f" [{c.unit}]" if c.unit else "") +
                                   ("\nREQUIRED" if c.required else "\noptional"), "factsimod")
            ws.column_dimensions[cell.column_letter].width = max(10, len(c.name) + 4)
            if c.kind == "dist-kind":
                dv = DataValidation(type="list", formula1='"' + ",".join(KINDS) + '"', allow_blank=True)
                ws.add_data_validation(dv)
                dv.add(f"{cell.column_letter}2:{cell.column_letter}500")


# ----------------------------------------------------------------- template
def template_scenario() -> Scenario:
    """Small worked example that shows every sheet in use (time 0 = Monday 00:00, night shift)."""
    return Scenario(
        name="template",
        layout=Layout(width=30, height=16, obstacles=[Rect(x=14.5, y=0, w=1, h=6)],
                      wip_areas=[WipArea(id="WIP-SEW", x=17, y=9, w=3, h=2, machines=["SEW-1", "SEW-2"])],
                      conveyors=[Conveyor(id="BELT-1", start="PACK-1", end="SINK", speed=20,
                                          points=[(26, 2.5), (29, 2.5), (29, 13.5)])]),
        machine_types=[MachineType(id="CUT", w=2.5, h=1.5, color="#5b8def"),
                       MachineType(id="SEW", w=2.0, h=1.5, color="#8e6bd1"),
                       MachineType(id="PACK", w=3.0, h=2.0, color="#e07a5f"),
                       MachineType(id="PRESS", w=2.5, h=1.5, color="#6d8f3a")],
        machines=[
            Machine(id="CUT-1", type="CUT", x=7, y=11, default_time=Dist(kind="tri", a=3, b=4, c=6),
                    mtbf=Dist(kind="exp", a=120), mttr=Dist(kind="tri", a=5, b=8, c=15)),
            Machine(id="SEW-1", type="SEW", x=22, y=12, default_time=Dist(kind="normal", a=7, b=1),
                    process_time={"B": Dist(kind="normal", a=9, b=1.5)}, queue_capacity=4),
            Machine(id="SEW-2", type="SEW", x=22, y=8, default_time=Dist(kind="normal", a=7, b=1)),
            Machine(id="PACK-1", type="PACK", x=26, y=4, default_time=Dist(kind="const", a=3),
                    setup_time=Dist(kind="uniform", a=1, b=2)),
            Machine(id="PRESS-1", type="PRESS", x=7, y=4, default_time=Dist(kind="const", a=6),
                    setup_time=Dist(kind="const", a=15), generator=True, output_slots=2, start_offset=60,
                    campaign=[CampaignItem(product="LID", duration=240), CampaignItem(product="TRAY", count=20)]),
        ],
        workers=[WorkerPool(id="OP", skill="sewing", count=2, home_x=20, home_y=14, calendar="3x8")],
        calendars=[Calendar(id="3x8", shifts=[(360, 840), (840, 1320), (1320, 1800)], stagger=True,
                            breaks=[(600, 15), (720, 30), (1080, 15), (1200, 30), (120, 15), (240, 30)])],
        products=[Product(id="A", color="#f2a541", attrs={"kg": 1.2},
                          routing=[Operation(machine_type="CUT", scrap_rate=0.05),
                                   Operation(machine_type="SEW", skill="sewing")]),
                  Product(id="B", color="#4caf50", attrs={"kg": 0.8},
                          routing=[Operation(machine_type="SEW", skill="sewing")]),
                  Product(id="CARTON", color="#a1887f", attrs={"kg": 0.3}),  # purchased: straight to PACK
                  Product(id="BOX", color="#26a69a", routing=[Operation(machine_type="PACK")],
                          components={"A": 2, "B": 1, "CARTON": 1}, kit_buffer=3),
                  Product(id="LID", color="#7e57c2", routing=[Operation(machine_type="PRESS")]),  # made by PRESS-1
                  Product(id="TRAY", color="#c0ca33", routing=[Operation(machine_type="PRESS")])],
        arrivals=[Arrival(product="A", interarrival=Dist(kind="exp", a=6), source_x=1, source_y=11),
                  Arrival(product="B", interarrival=Dist(kind="exp", a=12), source_x=1, source_y=5),
                  Arrival(product="CARTON", interarrival=Dist(kind="const", a=12), source_x=1, source_y=2)],
        movers=[MoverPool(id="H", kind="handler", count=1, speed=60, home_x=12, home_y=14)],
        supplies=[Supply(item="TAPE", machine="PACK-1", use_per=1, unit_qty=20, reorder_point=5, initial=8,
                         source_x=27, source_y=8)],
        transport=[TransportRule(start="CUT", end="SEW", batch=5, max_wait=30, movers={"OPERATOR": 70, "H": 30},
                                 handling=0.5)],
        run=RunSettings(horizon=480, sink_x=29, sink_y=14),
    )


def _movers(s) -> dict[str, float]:
    """'OPERATOR:60; FL:40' -> {'OPERATOR': 60.0, 'FL': 40.0}; a bare name counts as share 1."""
    out: dict[str, float] = {}
    for part in str(s).replace(",", ";").split(";"):
        if part.strip():
            name, _, w = part.partition(":")
            out[name.strip()] = float(w) if w.strip() else 1.0
    return out


def write_template(path: str | Path) -> None:
    export_excel(template_scenario(), path)


# ----------------------------------------------------------------- import
def _read(path: str | Path) -> dict[str, pd.DataFrame]:
    try:
        x = pd.read_excel(path, sheet_name=None)
    except Exception as ex:  # not an xlsx, corrupt, ...
        raise ExcelFormatError(f"Cannot read workbook: {ex}") from ex
    out = {}
    for name, df in x.items():
        key = next((s for s in FORMAT if s.lower() == str(name).strip().lower()), None)
        if key:
            df = df.rename(columns=lambda c: str(c).strip().lower()).dropna(how="all")
            out[key] = df
    return out


def _rows(x: dict, sheet: str, errs: list | None = None):
    """Yield (excel row number, row dict) after checking required columns exist. With `errs`, a row
    with an empty required cell is noted there and skipped instead of stopping the import."""
    df = x[sheet]
    cols = FORMAT[sheet][2]
    missing = [c.name for c in cols if c.required and c.name not in df.columns]
    if missing:
        raise ExcelFormatError(f"Sheet '{sheet}': missing column(s) {', '.join(missing)}")
    for i, r in enumerate(df.to_dict("records")):
        excel_row = i + 2
        for c in cols:
            if c.required and _nan(r.get(c.name)):
                msg = f"Sheet '{sheet}' row {excel_row}: column '{c.name}' is empty"
                if errs is None:
                    raise ExcelFormatError(msg)
                errs.append(msg)
                break
        else:
            yield excel_row, r


def _each(errs: list, x: dict, sheet: str, build) -> list:
    """Build one object per row; a row that fails is noted in `errs` (sheet, row, why) and skipped."""
    out = []
    for n, r in _rows(x, sheet, errs):
        try:
            out.append(build(r))
        except Exception as ex:  # noqa: BLE001 - every row problem is reported, the import goes on
            errs.append(f"Sheet '{sheet}' row {n}: {_why(ex)}")
    return out


def _why(ex: Exception) -> str:
    """The readable part of a (pydantic) error message."""
    msg = str(ex)
    if "Value error, " in msg:
        return msg.split("Value error, ")[-1].split("[type=")[0].strip()
    return msg.splitlines()[0] if "validation error" not in msg else msg.replace("\n", " ")


def import_excel(path: str | Path, base: Scenario | None = None) -> Scenario:
    """Read the workbook. Optional sheets that are missing are taken from `base`. Row problems are
    collected and reported together; nothing is imported while there are any."""
    b = base or Scenario(name=Path(path).stem)
    x = _read(path)
    errs: list[str] = []
    for sheet, (required, _, _) in FORMAT.items():
        if required and sheet not in x:
            raise ExcelFormatError(f"Missing sheet '{sheet}' (download the template to see the format)")

    types = _each(errs, x, "MachineTypes", lambda r: MachineType(
        id=_txt(r["id"]), w=_num(r.get("w"), 2.0), h=_num(r.get("h"), 1.5),
        color=_txt(r.get("color"), "#5b8def"), height=_num(r.get("height"), 1.2),
        cost_hour=_num(r.get("cost_hour"), 0.0)))
    machines = _each(errs, x, "Machines", lambda r: Machine(
        id=_txt(r["id"]), type=_txt(r["type"]), x=float(r["x"]), y=float(r["y"]), rotation=_num(r.get("rotation"), 0.0),
        capacity=_int(r.get("capacity"), 1), queue_capacity=_int(r.get("queue_capacity")),
        default_time=_cols2d(r, "time"), setup_time=_cols2d(r, "setup"),
        mtbf=_cols2d(r, "mtbf"), mttr=_cols2d(r, "mttr"), generator=_yes(r.get("generator")),
        output_slots=_int(r.get("output_slots")), start_offset=_num(r.get("start_offset"), 0.0),
        calendar=_txt(r.get("calendar")), rate_attr=_txt(r.get("rate_attr")), scrap_bin=_txt(r.get("scrap_bin")),
        scrap_product=_txt(r.get("scrap_product")), setup_scrap=attrs_from_text(_txt(r.get("setup_scrap"), "")),
        preempt=_yes(r.get("preempt")), pm_every=_num(r.get("pm_every")), pm_time=_num(r.get("pm_time"), 0.0)))
    mby = {m.id: m for m in machines}
    if "Campaigns" in x:
        for n, r in _rows(x, "Campaigns", errs):
            mid = _txt(r["machine"])
            if mid not in mby:
                errs.append(f"Sheet 'Campaigns' row {n}: unknown machine '{mid}'")
                continue
            try:
                mby[mid].campaign.append(CampaignItem(product=_txt(r["product"]), duration=_num(r.get("duration")),
                                                      count=_int(r.get("count"))))
            except ValueError as ex:
                errs.append(f"Sheet 'Campaigns' row {n}: {_why(ex)}")
        for m in machines:  # item checks (both set, only the last open-ended, ...)
            try:
                Machine.model_validate(m.model_dump())
            except ValueError as ex:
                errs.append(f"Sheet 'Campaigns': {_why(ex)}")
    if "ProcessTimes" in x:
        for n, r in _rows(x, "ProcessTimes", errs):
            mid = _txt(r["machine"])
            if mid not in mby:
                errs.append(f"Sheet 'ProcessTimes' row {n}: unknown machine '{mid}'")
                continue
            try:
                mby[mid].process_time[_txt(r["product"])] = _cols2d(r, "time")
            except ValueError as ex:
                errs.append(f"Sheet 'ProcessTimes' row {n}: {_why(ex)}")

    colors = {p.id: p.color for p in b.products}
    amounts = {p.id: p.attrs for p in b.products}  # no attrs column (older workbook): keep the app's amounts
    sinks = {p.id: p.sink for p in b.products}
    costs = {p.id: p.cost for p in b.products}
    if "Products" in x:
        has_attrs = "attrs" in x["Products"].columns
        for n, r in _rows(x, "Products", errs):
            if not _nan(r.get("color")):
                colors[_txt(r["id"])] = _txt(r["color"])
            if "sink" in x["Products"].columns:
                sinks[_txt(r["id"])] = _txt(r.get("sink"))
            if "cost" in x["Products"].columns:
                costs[_txt(r["id"])] = _num(r.get("cost"), 0.0)
            if has_attrs:
                try:
                    amounts[_txt(r["id"])] = attrs_from_text(_txt(r.get("attrs"), ""))
                except ValueError as ex:
                    errs.append(f"Sheet 'Products' row {n}: column 'attrs': {_why(ex)}")
    workers = _each(errs, x, "Workers", lambda r: WorkerPool(
        id=_txt(r["id"]), skill=_txt(r["skill"]), count=_int(r.get("count"), 1), speed=_num(r.get("speed"), 60.0),
        home_x=_num(r.get("home_x"), 1.0), home_y=_num(r.get("home_y"), 1.0),
        skills=_list(r.get("skills")), calendar=_txt(r.get("calendar")),
        cost_hour=_num(r.get("cost_hour"), 0.0))) if "Workers" in x else b.workers

    prods = []
    steps = list(_rows(x, "Routings", errs))
    order: list[str] = []
    by_prod: dict[str, list] = {}
    for n, r in steps:
        pid = _txt(r["product"])
        if pid not in by_prod:
            order.append(pid)
        by_prod.setdefault(pid, []).append((_int(r["step"]), n, r))
    bom: dict[str, dict] = {}
    if "BOM" in x:
        for n, r in _rows(x, "BOM", errs):
            pid, comp = _txt(r["product"]), _txt(r["component"])
            b_ = bom.setdefault(pid, {"components": {}, "output_qty": 1, "kit_buffer": None, "output_per": None})
            if comp in b_["components"]:
                errs.append(f"Sheet 'BOM' row {n}: component '{comp}' listed twice for '{pid}'")
                continue
            qty = _int(r["qty"])
            if qty is None or qty < 1:
                errs.append(f"Sheet 'BOM' row {n}: column 'qty' must be a whole number >= 1")
                continue
            b_["components"][comp] = qty
            if not _nan(r.get("output_qty")):
                b_["output_qty"] = _int(r["output_qty"])
            if not _nan(r.get("kit_buffer")):
                b_["kit_buffer"] = _int(r["kit_buffer"])
            if not _nan(r.get("output_per")):
                b_["output_per"] = _txt(r["output_per"])
            for q in (comp, pid):
                if q not in order:
                    order.append(q)  # purchased part / product without routing rows
    listed = [_txt(r["id"]) for _, r in _rows(x, "Products", errs)] if "Products" in x else []
    extra = [a for a in (_txt(r["product"]) for _, r in _rows(x, "Arrivals", errs)) if a not in order]
    bins = [m.scrap_product for m in machines if m.scrap_product]  # a bin product may have no routing rows
    known = set(order) | set(extra) | set(bins)
    order = list(dict.fromkeys([q for q in listed if q in known] + order + extra + bins))
    for k, pid in enumerate(order):
        try:
            ops = [Operation(machine_type=_txt(r["machine_type"]), skill=_txt(r.get("skill")),
                             scrap_rate=_num(r.get("scrap_rate"), 0.0), goto=goto_from_text(_txt(r.get("goto"), "")))
                   for _, _, r in sorted(by_prod.get(pid, []), key=lambda s: s[0])]
            prods.append(Product(id=pid, routing=ops, color=colors.get(pid, PALETTE[k % len(PALETTE)]),
                                 attrs=amounts.get(pid, {}), sink=sinks.get(pid), cost=costs.get(pid, 0.0),
                                 **bom.get(pid, {})))
        except ValueError as ex:
            errs.append(f"Product {pid} (sheet 'Routings'): {_why(ex)}")

    arrs = _each(errs, x, "Arrivals", lambda r: Arrival(
        product=_txt(r["product"]), interarrival=_cols2d(r, "iat"), quantity=_int(r.get("quantity")),
        source_x=_num(r.get("source_x"), 1.0), source_y=_num(r.get("source_y"), 12.0), order=_txt(r.get("order")),
        start=_num(r.get("start"), 0.0), due=_num(r.get("due"))))

    movers = _each(errs, x, "Movers", lambda r: MoverPool(
        id=_txt(r["id"]), kind=_txt(r.get("kind"), "handler"), count=_int(r.get("count"), 1),
        speed=_num(r.get("speed"), 60.0), capacity=_int(r.get("capacity")), home_x=_num(r.get("home_x"), 1.0),
        home_y=_num(r.get("home_y"), 1.0), speed_empty=_num(r.get("speed_empty")), handling=_num(r.get("handling"), 0.0),
        stack_time=_num(r.get("stack_time"), 0.0), can_stack=_nan(r.get("can_stack")) or _yes(r.get("can_stack")),
        driver_skill=_txt(r.get("driver_skill")), calendar=_txt(r.get("calendar")),
        cost_hour=_num(r.get("cost_hour"), 0.0))) if "Movers" in x else b.movers
    transport = _each(errs, x, "Transport", lambda r: TransportRule(
        start=_txt(r["start"]), end=_txt(r["end"]), batch=_int(r.get("batch"), 1), max_wait=_num(r.get("max_wait")),
        movers=_movers(r.get("movers")) if not _nan(r.get("movers")) else {"SELF": 1.0},
        handling=_num(r.get("handling"), 0.0), time=_cols2d(r, "time"), priority=_int(r.get("priority"), 0),
        mode=_txt(r.get("mode"), "share"))) if "Transport" in x else b.transport

    calendars = _each(errs, x, "Calendars", lambda r: Calendar(
        id=_txt(r["id"]), shifts=shifts_from_text(_txt(r.get("shifts"), "")),
        breaks=breaks_from_text(_txt(r.get("breaks"), "")), days=_int(r.get("days"), 7),
        stagger=_yes(r.get("stagger")))) if "Calendars" in x else b.calendars

    supplies = _each(errs, x, "Supplies", lambda r: Supply(
        item=_txt(r["item"]), machine=_txt(r["machine"]), use_per=_num(r.get("use_per"), 1.0),
        use_attr=_txt(r.get("use_attr")), unit_qty=_num(r.get("unit_qty"), 1.0),
        reorder_point=_num(r.get("reorder_point"), 0.0), initial=_num(r.get("initial")),
        source_x=float(r["source_x"]), source_y=float(r["source_y"]))) if "Supplies" in x else b.supplies

    run = b.run
    if "Run" in x and len(x["Run"]):
        r = next(_rows(x, "Run"))[1]
        vals = {c.name: r.get(c.name) for c in FORMAT["Run"][2] if not _nan(r.get(c.name))}
        for k in ("seed", "replications"):
            if k in vals:
                vals[k] = int(vals[k])
        if "diagonal_moves" in vals:
            vals["diagonal_moves"] = _yes(vals["diagonal_moves"])
        run = RunSettings(**{**b.run.model_dump(), **vals})

    L = b.layout.model_copy(deep=True)
    if "Layout" in x and len(x["Layout"]):
        r = next(_rows(x, "Layout"))[1]
        L.width, L.height, L.cell = float(r["width"]), float(r["height"]), _num(r.get("cell"), L.cell)
    if "Obstacles" in x:
        L.obstacles = _each(errs, x, "Obstacles", lambda r: Rect(x=float(r["x"]), y=float(r["y"]),
                                                            w=float(r["w"]), h=float(r["h"])))
    if "WipAreas" in x:
        L.wip_areas = _each(errs, x, "WipAreas", lambda r: WipArea(
            id=_txt(r["id"]), x=float(r["x"]), y=float(r["y"]), w=float(r["w"]), h=float(r["h"]),
            capacity=_int(r.get("capacity")), machines=_list(r.get("machines")),
            color=_txt(r.get("color"), "#7cb342"), slot_w=_num(r.get("slot_w"), 0.7), slot_h=_num(r.get("slot_h"), 0.7),
            gap=_num(r.get("gap"), 0.0), levels=_int(r.get("levels"), 1), lane_dir=_txt(r.get("lane_dir"), "x"),
            aisle_every=_int(r.get("aisle_every"), 0), aisle_w=_num(r.get("aisle_w"), 0.0),
            rotation=_num(r.get("rotation"), 0.0), min_dwell=_num(r.get("min_dwell"), 0.0),
            pick_rule=_txt(r.get("pick_rule"), "fifo"), lane_key=_txt(r.get("lane_key"), "none"),
            lane_close_after=_num(r.get("lane_close_after"))))
    if "Conveyors" in x:
        L.conveyors = _each(errs, x, "Conveyors", lambda r: Conveyor(
            id=_txt(r["id"]), start=_txt(r["start"]), end=_txt(r["end"]), speed=_num(r.get("speed"), 15.0),
            capacity=_int(r.get("capacity")), points=_str2pts(r.get("points"))))

    if errs:
        more = f"\n... and {len(errs) - 25} more" if len(errs) > 25 else ""
        raise ExcelFormatError(f"{len(errs)} problem(s) - fix them in the workbook:\n" + "\n".join(errs[:25]) + more)
    try:
        return Scenario(name=b.name, layout=L, buffers=b.buffers, machine_types=types, machines=machines,
                        workers=workers, products=prods, arrivals=arrs, movers=movers, transport=transport,
                        calendars=calendars, supplies=supplies, run=run)
    except Exception as ex:  # cross-reference errors (unknown type, skill, product ...)
        msg = str(ex).split("Value error, ")[-1].split("[type=")[0].strip()
        raise ExcelFormatError(f"Workbook is inconsistent: {msg}") from ex


def main() -> None:
    """factsimod-template [out.xlsx] – write the example workbook."""
    import sys

    out = Path(sys.argv[1] if len(sys.argv) > 1 else "factsimod_template.xlsx")
    write_template(out)
    print(f"Template written to {out}")


if __name__ == "__main__":
    main()
