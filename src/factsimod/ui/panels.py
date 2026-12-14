"""Reusable editor widgets. Each edits a scenario object in place and calls `changed()`.

A typed value is checked against the object's schema rules before it is written. A value that breaks
them is not written: the field shows why (red, under the field) and the model keeps its last valid value."""
from __future__ import annotations

from collections.abc import Callable

from nicegui import ui
from pydantic import ValidationError

from factsimod.scenario.models import Dist

KINDS = {"const": "constant", "exp": "exponential (random, memoryless)", "uniform": "uniform (low - high)",
         "tri": "triangular (low, most likely, high)", "normal": "normal (mean, std)",
         "lognormal": "lognormal (mean, std; skewed right)"}
# (label for a, b, c) per distribution kind; None = field not used
FIELDS = {
    "const": ("value", None, None),
    "exp": ("mean", None, None),
    "uniform": ("low", "high", None),
    "tri": ("low", "mode", "high"),
    "normal": ("mean", "std", None),
    "lognormal": ("mean", "std", None),
}
# Time units the editors offer; the model always stores minutes
UNITS = {"s": 1 / 60, "min": 1.0, "h": 60.0}
POINT_UNITS = {**UNITS, "d": 1440.0}  # a point in time (release, due) may be days after the start


def schema_error(model, data: dict) -> str | None:
    """Why `data` is not a valid `model` (its own rules), or None."""
    try:
        model.model_validate(data)
    except ValidationError as ex:
        return "; ".join(e["msg"].removeprefix("Value error, ") for e in ex.errors())
    return None


def mark(field, err: str | None) -> None:
    """Show (or clear) a field's error under it (NiceGUI's own error state; its automatic validation, which
    would clear it right after the change handler, is switched off for the field)."""
    field.without_auto_validation()
    field.error = err


def _range_error(v: float, lo, hi) -> str | None:
    if lo is not None and v < lo:
        return f"must be ≥ {lo:g}"
    if hi is not None and v > hi:
        return f"must be ≤ {hi:g}"
    return None


def num(label: str, obj, attr: str, changed: Callable, *, cast=float, **props) -> ui.number:
    """A number field bound to `obj.attr`. `min` / `max` are checked like the schema rules (no silent
    clamping): an out-of-range or invalid value is shown as an error and not written."""
    lo, hi = props.pop("min", None), props.pop("max", None)

    def _set(e):
        if e.value is None:
            return
        v = cast(e.value)
        err = _range_error(v, lo, hi) or schema_error(type(obj), {**obj.model_dump(), attr: v})
        mark(e.sender, err)
        if err:
            return
        setattr(obj, attr, v)
        changed()
    return ui.number(label, value=getattr(obj, attr), on_change=_set, **props).props("dense outlined").classes("w-full")


def unit_of(minutes: float | None, units: dict = UNITS) -> str:
    """The unit a time is shown in by default: seconds below 1 min, whole days / hours from 2 of them,
    else minutes."""
    if minutes is None or minutes == 0:
        return "min"
    if minutes < 1:
        return "s"
    for u in ("d", "h"):
        if u in units and minutes >= 2 * units[u] and abs(minutes / units[u] - round(minutes / units[u])) < 1e-9:
            return u
    return "min"


@ui.refreshable
def dist_editor(label: str, d: Dist, changed: Callable, time: bool = True) -> None:
    """Kind selector, a time unit (`time` = False: a rate, no unit) and only the parameters that kind
    needs. The parameters are checked together (low <= high ...): while they do not fit, the model keeps
    the last valid distribution."""
    ui.label(label).classes("text-sm text-gray-600 mt-1")
    unit = {"u": unit_of(d.mean()) if time else "min"}
    vals = {"a": d.a, "b": d.b, "c": d.c}
    fields: dict = {}

    def set_kind(e):
        d.kind = e.value
        _fill_defaults(d)
        changed()
        dist_editor.refresh()

    def set_unit(e):
        unit["u"] = e.value
        for attr, f in fields.items():
            f.set_value(_show(vals[attr], unit["u"]))

    def commit(attr: str, e) -> None:
        if e.value is None:
            return
        vals[attr] = float(e.value) * UNITS[unit["u"]]
        err = schema_error(Dist, {"kind": d.kind, **vals}) or negative_error(Dist.model_construct(kind=d.kind, **vals))
        for a_, f in fields.items():
            mark(f, err if a_ == attr else None)
        if err:
            return
        d.a, d.b, d.c = vals["a"], vals["b"], vals["c"]
        changed()

    with ui.row().classes("w-full no-wrap gap-1"):
        ui.select(KINDS, value=d.kind, on_change=set_kind).props("dense outlined options-dense").classes("flex-1")
        if time:
            ui.select(list(UNITS), value=unit["u"], on_change=set_unit).props("dense outlined options-dense"
                                                                              ).classes("w-20").tooltip(
                "Unit of the values (the model keeps minutes)")
    with ui.row().classes("w-full no-wrap gap-1"):
        for attr, name in zip("abc", FIELDS[d.kind]):
            if name:
                fields[attr] = ui.number(name, value=_show(vals[attr], unit["u"]),
                                         on_change=lambda e, a=attr: commit(a, e)
                                         ).props("dense outlined").classes("flex-1 min-w-0")


def dist_text(d: Dist, rate: str | None = None) -> str:
    """Short text of a time distribution in a readable unit ('4 min', '3 - 5 s', 'exp. mean 2 h');
    `rate` = a rate machine's attribute (values are that amount per minute)."""
    u = "min" if rate else unit_of(d.mean())
    f = UNITS[u]
    a, b, c = (None if x is None else f"{x / f:.3g}" for x in (d.a, d.b, d.c))
    unit = f"{rate}/min" if rate else u
    return {"const": f"{a} {unit}", "exp": f"exp. mean {a} {unit}", "uniform": f"{a} - {b} {unit}",
            "tri": f"{a} / {b} / {c} {unit}", "normal": f"{a} ± {b} {unit}",
            "lognormal": f"logn. {a} ± {b} {unit}"}[d.kind]


def dist_from_text(text: str, rate: bool = False) -> Dist:
    """The inverse of `dist_text` for table cells: '4', '4 min', '30 s', '3 - 5', '3 / 4 / 6 min',
    'exp 4' / 'exp. mean 4', '4 ± 1' (or +-), 'logn 4 ± 1'. A unit (s, min, h) may follow; default min.
    `rate` = values are a rate (no unit)."""
    t = str(text or "").strip().lower().replace("+-", "±").replace("–", "-")
    f = 1.0
    for u, k in sorted(UNITS.items(), key=lambda x: -len(x[0])):
        if not rate and t.endswith(" " + u) or t.endswith(u) and t[: -len(u)].strip()[-1:].isdigit():
            t, f = t[: -len(u)].strip(), k
            break
    if rate and "/min" in t:
        t = t.split()[0] if t.split() else t

    def n(x: str) -> float:
        return float(x.strip().replace(",", ".")) * f
    kind, body = "const", t
    for pre, k in (("exp. mean", "exp"), ("exp", "exp"), ("logn.", "lognormal"), ("logn", "lognormal")):
        if t.startswith(pre):
            kind, body = k, t[len(pre):].strip()
            break
    try:
        d = _parse_dist(kind, body, n)
    except (ValueError, ValidationError) as ex:
        why = ex.errors()[0]["msg"].removeprefix("Value error, ") if isinstance(ex, ValidationError) else (
            "not a number")
        raise ValueError(f"'{text}': {why} - write e.g. 4, 30 s, 3 - 5, 3 / 4 / 6, exp 4, 4 ± 1") from ex
    err = negative_error(d)
    if err:
        raise ValueError(f"'{text}': {err}")
    return d


def negative_error(d: Dist) -> str | None:
    """Times and rates cannot be negative (the schema allows it for some kinds; the UI does not)."""
    return "values must be ≥ 0" if any(x is not None and x < 0 for x in (d.a, d.b, d.c)) else None


def _parse_dist(kind: str, body: str, n) -> Dist:
    if kind == "exp":
        return Dist(kind="exp", a=n(body))
    if "±" in body:
        a, b = body.split("±", 1)
        return Dist(kind="normal" if kind == "const" else kind, a=n(a), b=n(b))
    if "/" in body:
        a, b, c = body.split("/")
        return Dist(kind="tri", a=n(a), b=n(b), c=n(c))
    if "-" in body[1:]:  # 'low - high' (a leading '-' is a sign)
        a, b = body[0] + body[1:].split("-", 1)[0], body[1:].split("-", 1)[1]
        return Dist(kind="uniform", a=n(a), b=n(b))
    return Dist(kind="const", a=n(body))


def _show(minutes: float | None, unit: str) -> float | None:
    return None if minutes is None else round(minutes / UNITS[unit], 6)


def _fill_defaults(d: Dist) -> None:
    """Give unused-before parameters a sensible value when the kind changes."""
    lb, lc = FIELDS[d.kind][1:]
    if lb and d.b is None:
        d.b = round(d.a * (1.3 if d.kind == "tri" else 1.5 if d.kind == "uniform" else 0.2), 2)
    if lc and d.c is None:
        d.c = round(d.a * 1.8, 2)


def time_field(label: str, obj, attr: str, changed: Callable, *, optional: bool = False, lo: float = 0.0,
               point: bool = False) -> ui.row:
    """A time (stored in minutes) with a unit picker s / min / h; `point` = a point in time after the
    run start (release, due), which may also be given in days."""
    units = POINT_UNITS if point else UNITS
    cur = getattr(obj, attr)
    unit = {"u": unit_of(cur, units)}

    def show(v):
        return None if v is None else round(v / units[unit["u"]], 6)

    def _set(e):
        if e.value is None:
            if optional:
                setattr(obj, attr, None)
                mark(e.sender, None)
                changed()
            return
        v = float(e.value) * units[unit["u"]]
        err = (f"must be ≥ {lo:g}" if v < lo else None) or schema_error(type(obj), {**obj.model_dump(), attr: v})
        mark(e.sender, err)
        if not err:
            setattr(obj, attr, v)
            changed()

    def set_unit(e):
        unit["u"] = e.value
        field.set_value(show(getattr(obj, attr)))

    with ui.row().classes("flex-1 no-wrap gap-0 min-w-0") as row:
        field = ui.number(f"{label}", value=show(cur), on_change=_set).props(
            "dense outlined" + (" clearable" if optional else "")).classes("flex-1 min-w-0")
        ui.select(list(units), value=unit["u"], on_change=set_unit).props("dense outlined options-dense").classes(
            "w-20")
    return row


def swatch(color: str, size: int = 14) -> None:
    """A small coloured square (machine type, product, area colour)."""
    ui.element("span").style(f"display:inline-block;flex:none;width:{size}px;height:{size}px;border-radius:3px;"
                             f"background:{color};box-shadow:inset 0 0 0 1px rgba(0,0,0,.15)")


def color_button(color: str, on_pick: Callable[[str], None], tip: str = "Colour") -> ui.button:
    """A round button showing `color`; clicking opens a colour picker."""
    with ui.button().props("dense round unelevated size=sm").style(
            f"background:{color} !important;min-width:22px;min-height:22px") as b:
        ui.color_picker(on_pick=lambda e: (b.style(f"background:{e.color} !important"), on_pick(e.color)))
    b.tooltip(tip)
    return b
