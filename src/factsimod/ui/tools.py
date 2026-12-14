"""View tools: what a click or drag in the 3D view does.

Tools: select (V), place machine (M), WIP area (A), wall (W), conveyor (B), measure (D),
zoom to an area (Z). View: wheel zooms towards the cursor, F fits the floor, L shows / hides labels.
Select tool: click = select, Shift+click = add / remove, drag = move (moves the whole selection),
right click (without dragging) = context menu, Delete = delete, T = rotate 90°, arrows = nudge,
Ctrl+C / Ctrl+V / Ctrl+D = copy / paste / duplicate. Multi-selection: align and distribute in the
Layout tab.
"""
from __future__ import annotations

import copy
import math

from nicegui import events, ui

from factsimod.layout.geometry import footprint, snap_rotation
from factsimod.layout.paths import PathService, polyline_length
from factsimod.layout.validate import is_error
from factsimod.scenario.edit import next_id
from factsimod.scenario.models import Machine, Rect, WipArea
from factsimod.ui.scene_view import LABEL_KINDS

TOOLS = [("select", "near_me", "Select and move (V) - Shift+click adds to the selection, right click for a menu"),
         ("machine", "precision_manufacturing", "Place machines: click the floor (M)"),
         ("area", "highlight_alt", "Draw a WIP area: click two corners (A)"),
         ("wall", "fence", "Draw a wall / obstacle: click two corners (W)"),
         ("belt", "linear_scale", "Draw a conveyor: click a station, the bends, then the end station (B)"),
         ("measure", "straighten", "Measure: click two points - straight and walking distance (D)")]
TOOL_KEYS = {"KeyV": "select", "KeyM": "machine", "KeyA": "area", "KeyW": "wall", "KeyB": "belt", "KeyD": "measure",
             "KeyZ": "zoom"}
HINTS = {
    "machine": "Click the floor to place a {type} · Esc to stop",
    "area": "Click the first corner of the WIP area · Esc to cancel",
    "wall": "Click the first corner of the wall · Esc to cancel",
    "belt": "Click the start station (machine, IN or OUT) · Esc to cancel",
    "measure": "Click the first point",
    "zoom": "Click one corner of the area to zoom to · Esc to cancel",
}
MEASURE = "#e91e63"
MOVABLE = ("machine", "area", "obstacle", "source", "sink")


def parse_name(name: str | None):
    """Scene object name -> (kind, key) or None."""
    if not name:
        return None
    if name == "sink":
        return ("sink", "")
    head, _, key = name.partition(":")
    kind = {"m": "machine", "a": "area", "o": "obstacle", "c": "conveyor", "src": "source", "p": "part",
            "wh": "worker", "mh": "mover"}.get(head)
    if kind is None or not key:
        return None
    if kind in ("obstacle", "source"):
        try:
            return (kind, int(key))
        except ValueError:
            return None
    return (kind, key)


class Tools:
    # ------------------------------------------------------------ toolbar
    def build_toolbar(self) -> None:
        with ui.row().classes("absolute top-2 left-2 items-center gap-0 no-wrap bg-white/95 rounded-lg shadow px-1"):
            self.tool_btns = {}
            for key, icon, tip in TOOLS:
                self.tool_btns[key] = ui.button(icon=icon, on_click=lambda k=key: self.set_tool(k)).props(
                    "flat dense").classes("fsm-tool").tooltip(tip)
            self.type_pick = ui.select([t.id for t in self.sc.machine_types], value=self.place_type,
                                       on_change=self._pick_type).props("dense borderless options-dense"
                                                                        ).classes("w-24 ml-1").tooltip("Machine type to place")
        self.hint = ui.label("").classes("absolute top-12 left-2 text-xs bg-slate-800/85 text-white rounded px-2 py-1 "
                                         "pointer-events-none")
        with ui.row().classes("absolute top-2 right-2 items-center gap-1 no-wrap"):
            self.view_toggle = ui.toggle(["2.5D", "Top"], value=self.view.view, on_change=lambda e: self.view.set_view(
                e.value)).props("dense no-caps toggle-color=primary").classes("bg-white/95 shadow rounded")
            self.tool_btns["zoom"] = ui.button(icon="zoom_in_map", on_click=lambda: self.set_tool("zoom")).props(
                "dense round color=white").tooltip("Zoom to an area: click two corners (Z) · the wheel zooms "
                                                   "towards the cursor")
            ui.button(icon="fit_screen", on_click=self.view.fit).props("dense round color=white text-color=grey-9"
                                                                         ).tooltip("Fit the floor (F)")
            with (ui.button().props("dense round color=white") as self.label_btn, ui.menu(),
                  ui.column().classes("gap-0 p-2")):
                self.label_all = ui.switch("Labels (L)", value=self.view.labels,
                                           on_change=lambda e: self.toggle_labels(e.value))
                ui.separator()
                for kind, text in LABEL_KINDS.items():
                    ui.checkbox(text, value=kind not in self.view.hidden_labels,
                                on_change=lambda e, k=kind: self.view.set_label_kind(k, e.value)).props("dense")
            self.label_btn.tooltip("Labels: all on / off (L) or by kind")
            with ui.button(icon="report_problem").props("dense round color=white text-color=grey-9") as self.warn_btn:
                self.warn_badge = ui.badge("0", color="red").props("floating rounded")
                with ui.menu().classes("max-w-[520px]"):
                    self.issue_menu()
            self.warn_btn.tooltip("Model check - click a warning to go to the object")
        with ui.element("div").classes("fsm-ctx-anchor absolute w-px h-px"):
            self.ctx_menu = ui.menu().props("no-parent-event")
        self.refresh_toolbar()

    def _pick_type(self, e) -> None:
        if e.value:
            self.place_type = e.value
            if self.tool == "machine":
                self.refresh_toolbar()

    def toggle_labels(self, on: bool | None = None) -> None:
        on = not self.view.labels if on is None else bool(on)
        if on != self.view.labels:
            self.view.set_labels(on)
            self.label_all.set_value(on)
            self.refresh_toolbar()

    def refresh_toolbar(self) -> None:
        for k, b in self.tool_btns.items():
            if k == "zoom":  # round view button: colour the icon only
                b.props(f"text-color={'primary' if k == self.tool else 'grey-9'}")
                continue
            b.props(f"color={'primary' if k == self.tool else 'grey-8'}")
            b.classes(add="bg-blue-100" if k == self.tool else "", remove="" if k == self.tool else "bg-blue-100")
        on = self.view.labels
        self.label_btn.props(f"icon={'label' if on else 'label_off'} text-color={'grey-9' if on else 'grey-5'}")
        types = [t.id for t in self.sc.machine_types]
        if self.place_type not in types:
            self.place_type = types[0] if types else None
        self.type_pick.set_options(types, value=self.place_type)
        self.type_pick.set_visibility(self.tool == "machine")
        self.set_hint(HINTS.get(self.tool, "").format(type=self.place_type or "machine"))

    def set_hint(self, text: str) -> None:
        self.hint.text = text
        self.hint.set_visibility(bool(text))

    def set_tool(self, tool: str) -> None:
        if tool == "machine" and not self.sc.machine_types:
            ui.notify("Add a machine type first (Process ▸ Machine types).", type="warning")
            return
        self.tool = tool
        self.tool_state = {}
        self.view.clear_overlay()
        self.refresh_toolbar()

    def cancel_tool(self) -> None:
        self.tool, self.tool_state = "select", {}
        if self.view is not None:
            self.view.clear_overlay()
        if hasattr(self, "tool_btns"):
            self.refresh_toolbar()

    def redraw_tool_overlay(self) -> None:
        """Previews are scene objects: draw them again after the scene was redrawn."""
        st = self.tool_state
        if "p0" in st:
            self.view.overlay_marker(*st["p0"])
        if st.get("pts"):
            self.view.overlay_path(st["pts"], color="#3949ab")
            self.view.overlay_marker(*st["pts"][0], color="#3949ab")
        if st.get("m"):
            self._draw_measure()

    # ------------------------------------------------------------ geometry helpers
    def snap(self, v: float, hi: float | None = None) -> float:
        step = self.sc.layout.cell
        v = round(v / step) * step
        return min(max(v, 0.0), hi) if hi is not None else v

    def _cbox(self, ref, o) -> tuple[float, float, float, float]:
        """Centre x, y and half width, half depth of a movable object."""
        kind = ref[0]
        if kind == "machine":
            w, h = footprint(self.sc.machine_type(o.type), o)
            return o.x, o.y, w / 2, h / 2
        if kind in ("area", "obstacle"):
            return o.x + o.w / 2, o.y + o.h / 2, o.w / 2, o.h / 2
        if kind == "source":
            return o.source_x, o.source_y, 0.9, 0.9
        if kind == "sink":
            return o.sink_x, o.sink_y, 0.9, 0.9
        raise ValueError(kind)

    def _set_center(self, ref, o, cx: float, cy: float) -> None:
        kind = ref[0]
        if kind == "machine":
            o.x, o.y = cx, cy
        elif kind in ("area", "obstacle"):
            o.x, o.y = cx - o.w / 2, cy - o.h / 2
        elif kind == "source":  # every arrival stream sharing this IN moves with it
            for a in self.sc.arrivals:
                if (a.source_x, a.source_y) == (o.source_x, o.source_y) and a is not o:
                    a.source_x, a.source_y = cx, cy
            o.source_x, o.source_y = cx, cy
        elif kind == "sink":
            o.sink_x, o.sink_y = cx, cy

    def move_refs(self, refs, dx: float, dy: float) -> None:
        L = self.sc.layout
        for ref in refs:
            o = self.obj_of(ref)
            if o is None or ref[0] not in MOVABLE:
                continue
            cx, cy, hw, hh = self._cbox(ref, o)
            nx = min(max(cx + dx, min(hw, L.width / 2)), max(L.width - hw, L.width / 2))
            ny = min(max(cy + dy, min(hh, L.height / 2)), max(L.height - hh, L.height / 2))
            self._set_center(ref, o, nx, ny)

    def after_move(self, refs) -> None:
        """Update the view after objects moved: cheap for machines alone, full redraw otherwise."""
        if all(r[0] == "machine" for r in refs) and not self.sc.layout.conveyors:
            for r in refs:
                o = self.obj_of(r)
                if o is not None:
                    self.view.place_machine(o)
            self.view.select(self.sel_viz())
            self.layout_changed()
        else:
            self.redraw()
        self.props_panel.refresh()
        self.machine_list.refresh()

    # ------------------------------------------------------------ clicks
    def on_scene_click(self, e: events.SceneClickEventArguments) -> None:
        floor = next(((h.x, h.y) for h in e.hits if h.object_name == "floor"), None)
        ref = next((r for r in (parse_name(h.object_name) for h in e.hits) if r is not None), None)
        if floor is not None:
            self.last_floor = floor
        if e.click_type == "fsmctx":
            self.open_ctx(ref, floor)
            return
        if e.click_type == "dblclick":
            if ref is not None and ref[0] in MOVABLE + ("conveyor",) and self.tool == "select":
                self.select([ref])
                self.focus_ref(ref)
            return
        tool = self.tool
        if tool == "select":
            if ref is None:
                if not e.shift:
                    self.select([], show=False)
            elif ref[0] == "part":
                self.follow_part(ref[1])
            elif ref[0] == "worker":
                self.exp_open["workers"] = True
                self.process_tab.refresh()
                self.show_tab("Process")
            elif ref[0] == "mover":
                self.exp_open["transport"] = True
                self.logistics_tab.refresh()
                self.show_tab("Logistics")
            else:
                self.select([ref], toggle=e.shift)
        elif tool == "machine" and floor is not None:
            L = self.sc.layout
            self.add_machine(self.place_type, self.snap(floor[0], L.width), self.snap(floor[1], L.height), select=False)
        elif tool in ("area", "wall", "zoom") and floor is not None:
            self.rect_click(*floor)
        elif tool == "belt":
            self.belt_click(ref, floor)
        elif tool == "measure" and floor is not None:
            self.measure_click(*floor)

    def focus_ref(self, ref) -> None:
        o = self.obj_of(ref)
        if o is None:
            return
        if ref[0] == "conveyor":
            pts = PathService(self.sc).conveyor_points(o)
            self.view.follow(sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        else:
            cx, cy, _, _ = self._cbox(ref, o)
            self.view.follow(cx, cy)

    def follow_part(self, pid: str) -> None:
        if self.replay is None or pid not in self.replay.tracks:
            return
        opts = list(self.follow_sel.options)
        if pid not in opts:
            return
        self.follow_sel.set_value(pid)
        ui.notify(f"Following {pid} ({self.replay.product.get(pid)}) - Esc stops", timeout=1500)

    # ------------------------------------------------------------ drag
    def on_drag_end(self, e: events.SceneDragEventArguments) -> None:
        ref = parse_name(e.object_name)
        if ref is None:
            return
        L = self.sc.layout
        kind, key = ref
        if kind in ("worker", "mover"):  # home positions of worker / mover pools
            pools = self.sc.workers if kind == "worker" else self.sc.movers
            pool = next((p for p in pools if p.id == key), None)
            if pool is not None:
                hx, hy = self.snap(e.x, L.width), self.snap(e.y, L.height)
                if (hx, hy) == (pool.home_x, pool.home_y):
                    return
                pool.home_x, pool.home_y = hx, hy
                self.redraw()
                (self.process_tab if kind == "worker" else self.logistics_tab).refresh()
            return
        o = self.obj_of(ref)
        if o is None:
            return
        cx, cy, hw, hh = self._cbox(ref, o)
        if kind == "machine":  # e.x, e.y = new centre
            nx, ny = self.snap(e.x), self.snap(e.y)
        elif kind in ("area", "obstacle"):  # group sits at the centre; snap the corner
            nx, ny = self.snap(e.x - hw) + hw, self.snap(e.y - hh) + hh
        else:
            nx, ny = self.snap(e.x), self.snap(e.y)
        if abs(nx - cx) < 1e-9 and abs(ny - cy) < 1e-9:  # a plain click also ends a "drag": nothing moved
            if abs(e.x - cx) > 1e-6 or abs(e.y - cy) > 1e-6:  # moved less than a grid step: put it back
                if kind == "machine":
                    self.view.machines[o.id].group.x = float("nan")  # force NiceGUI to send the position again
                    self.view.place_machine(o)
                else:
                    self.redraw()
            return
        group = [ref] + [r for r in self.sel if r != ref and r[0] in MOVABLE] if ref in self.sel else [ref]
        self.move_refs(group, nx - cx, ny - cy)
        if ref not in self.sel:
            self.sel = [ref]
        if kind in ("source", "sink"):
            self.process_tab.refresh()
        if kind == "area":
            self.logistics_tab.refresh()
        self.after_move(group)

    # ------------------------------------------------------------ rectangle tools (WIP area, wall)
    def rect_click(self, x: float, y: float) -> None:
        L = self.sc.layout
        x, y = self.snap(x, L.width), self.snap(y, L.height)
        st = self.tool_state
        if "p0" not in st:
            st["p0"] = (x, y)
            self.view.overlay_marker(x, y)
            self.set_hint("Click the opposite corner · Esc to cancel")
            return
        x0, y0 = st.pop("p0")
        self.view.clear_overlay()
        xa, xb = sorted((x0, x))
        ya, yb = sorted((y0, y))
        tool = self.tool
        if tool == "zoom":
            self.set_tool("select")
            self.view.zoom_to(xa, ya, xb, yb)
        elif tool == "area":
            w, h = max(xb - xa, 1.0), max(yb - ya, 1.0)
            self.set_tool("select")
            self.add_area(xa, ya, w, h)
        else:
            w, h = max(xb - xa, 0.5), max(yb - ya, 0.5)
            self.set_tool("select")
            self.add_obstacle(xa, ya, w, h)

    # ------------------------------------------------------------ conveyor tool
    def _station_of(self, ref):
        """(station name, point) for a clicked machine / IN / OUT, else None."""
        if ref is None:
            return None
        ps = PathService(self.sc)
        if ref[0] == "machine":
            return ref[1], ps.access_point(ref[1])
        if ref[0] == "source":
            a = self.obj_of(ref)
            return ("SOURCE", (a.source_x, a.source_y)) if a else None
        if ref[0] == "sink":
            return "SINK", (self.sc.run.sink_x, self.sc.run.sink_y)
        return None

    def start_belt_from(self, ref) -> None:
        self.set_tool("belt")
        self.belt_click(ref, None)

    def belt_click(self, ref, floor) -> None:
        st = self.tool_state
        station = self._station_of(ref)
        if "start" not in st:
            if station is None:
                ui.notify("Start the conveyor on a machine, IN or OUT.", timeout=1500)
                return
            if station[0] == "SINK":
                ui.notify("A conveyor cannot start at OUT.", type="warning")
                return
            st["start"], st["pts"] = station, [station[1]]
            self.set_hint(f"From {station[0]}: click the floor for bends, then the end station · Esc to cancel")
        elif station is not None and station[0] != st["start"][0]:
            if station[0] == "SOURCE":
                ui.notify("A conveyor cannot end at IN.", type="warning")
                return
            pts = st["pts"] + [station[1]]
            start = st["start"][0]
            self.set_tool("select")
            self.add_conveyor(start, station[0], [(round(x, 2), round(y, 2)) for x, y in pts] if len(pts) > 2 else [])
            return
        elif floor is not None:
            L = self.sc.layout
            st["pts"].append((self.snap(floor[0], L.width), self.snap(floor[1], L.height)))
        else:
            return
        self.view.clear_overlay()
        self.redraw_tool_overlay()

    # ------------------------------------------------------------ measure tool
    def measure_click(self, x: float, y: float) -> None:
        st = self.tool_state
        pts = st.get("m", [])
        if len(pts) >= 2:
            pts = []
        pts.append((round(x, 2), round(y, 2)))
        st["m"] = pts
        self.view.clear_overlay()
        self._draw_measure()

    def _draw_measure(self) -> None:
        pts = self.tool_state.get("m") or []
        if not pts:
            return
        self.view.overlay_marker(*pts[0], color=MEASURE)
        if len(pts) < 2:
            self.set_hint("Click the second point")
            return
        a, b = pts
        straight = math.dist(a, b)
        path = PathService(self.sc).path(a, b)
        walk = polyline_length(path)
        self.view.overlay_path([a, b], color="#7e57c2", dashed=True, z=0.06)
        self.view.overlay_path(path, color=MEASURE, label=f"{walk:.1f} m walk", z=0.12)
        sp = self.sc.run.part_speed
        self.set_hint(f"Straight {straight:.2f} m · walking path {walk:.2f} m (around machines and walls) · "
                      f"{walk / sp:.2f} min at {sp:g} m/min · click to measure again")

    # ------------------------------------------------------------ context menu
    def _mi(self, text: str, icon: str, fn, red: bool = False) -> None:
        with ui.menu_item(on_click=fn).classes("min-h-0 py-1" + (" text-red-700" if red else "")):
            with ui.item_section().props("avatar").classes("min-w-0 pr-2"):
                ui.icon(icon, size="xs")
            ui.item_section(text).classes("text-sm")

    def open_ctx(self, ref, floor) -> None:
        menu = self.ctx_menu
        menu.clear()
        with menu:
            if ref is not None and ref[0] in MOVABLE + ("conveyor",):
                if ref not in self.sel:
                    self.select([ref], show=False)
                n = len(self.sel)
                kind, key = ref
                title = {"machine": f"Machine {key}", "area": f"WIP area {key}", "obstacle": f"Wall {key + 1}"
                         if isinstance(key, int) else "Wall", "conveyor": f"Conveyor {key}", "source": "IN (source)",
                         "sink": "OUT (sink)"}[kind]
                ui.item_label(title + (f"  (+{n - 1} more selected)" if n > 1 else "")).props("header").classes(
                    "font-bold text-slate-700 py-1")
                self._mi("Properties", "tune", lambda: self.show_tab("Layout"))
                if kind == "machine":
                    self._mi("Rotate 90°   T", "rotate_right", lambda: self.rotate_selected(90))
                    self._mi("Add WIP area in front", "inventory_2", lambda: self.add_area_for(self.machine(key)))
                    self._mi("Draw conveyor from here", "linear_scale", lambda: self.start_belt_from(ref))
                    self._mi("Transport rule from here", "local_shipping", lambda: self.add_rule(start=key))
                if kind in ("machine", "area", "obstacle"):
                    self._mi("Duplicate   Ctrl+D", "content_copy", self.duplicate_sel)
                    self._mi("Copy   Ctrl+C", "copy_all", self.copy_sel)
                if kind in ("source", "sink"):
                    self._mi("Draw conveyor from here", "linear_scale", lambda: self.start_belt_from(ref))
                else:
                    ui.separator()
                    self._mi("Delete   Del", "delete", self.delete_selected, red=True)
            elif floor is not None:
                L = self.sc.layout
                x, y = self.snap(floor[0], L.width), self.snap(floor[1], L.height)
                ui.item_label(f"Floor at x {x:g}, y {y:g} m").props("header").classes("font-bold text-slate-700 py-1")
                if self.clipboard:
                    self._mi(f"Paste here ({len(self.clipboard)})   Ctrl+V", "content_paste", lambda: self.paste(at=(x, y)))
                for t in self.sc.machine_types[:8]:
                    self._mi(f"Add {t.id} here", "precision_manufacturing",
                             lambda t=t: self.add_machine(t.id, x, y))
                self._mi("WIP area here", "highlight_alt", lambda: self.add_area(x - 1.5, y - 1.0, 3.0, 2.0))
                self._mi("Wall here", "fence", lambda: self.add_obstacle(x - 0.5, y - 2.0, 1.0, 4.0))
                self._mi("Measure from here", "straighten", lambda: (self.set_tool("measure"), self.measure_click(x, y)))
                ui.separator()
                self._mi("Move OUT here", "logout", lambda: self._move_dock(("sink", ""), x, y))
                if self.sc.arrivals:
                    self._mi("Move IN here", "login", lambda: self._move_dock(("source", 0), x, y))
                self._mi("Fit view   F", "fit_screen", self.view.fit)
            else:
                return
        menu.open()

    def _move_dock(self, ref, x: float, y: float) -> None:
        o = self.obj_of(ref)
        cx, cy, _, _ = self._cbox(ref, o)
        self.move_refs([ref], x - cx, y - cy)
        self.process_tab.refresh()
        self.redraw()

    # ------------------------------------------------------------ edit commands on the selection
    def _snapshot_sel(self) -> list[tuple[str, dict]]:
        out = []
        for ref in self.sel:
            o = self.obj_of(ref)
            if o is not None and ref[0] in ("machine", "area", "obstacle"):
                out.append((ref[0], o.model_dump()))
        return out

    def copy_sel(self) -> None:
        snap = self._snapshot_sel()
        if not snap:
            ui.notify("Select machines, WIP areas or walls to copy.", timeout=1500)
            return
        self.clipboard = snap
        ui.notify(f"Copied {len(snap)} object(s) - Ctrl+V pastes, right click on the floor pastes there", timeout=1500)

    def duplicate_sel(self) -> None:
        snap = self._snapshot_sel()
        if snap:
            self._paste(snap, None)

    def paste(self, at=None) -> None:
        if not self.clipboard:
            ui.notify("Nothing copied yet (Ctrl+C).", timeout=1500)
            return
        self._paste(self.clipboard, at)
        self.clipboard = self._snapshot_sel()  # the next Ctrl+V continues the row

    def _paste(self, items: list[tuple[str, dict]], at) -> None:
        def box(kind, d):
            if kind == "machine":
                w, h = footprint(self.sc.machine_type(d["type"]), Machine(**d))
                return d["x"] - w / 2, d["y"] - h / 2, d["x"] + w / 2, d["y"] + h / 2
            return d["x"], d["y"], d["x"] + d["w"], d["y"] + d["h"]

        bs = [box(k, d) for k, d in items]
        x0, y0 = min(b[0] for b in bs), min(b[1] for b in bs)
        x1, y1 = max(b[2] for b in bs), max(b[3] for b in bs)
        if at is None:
            dx, dy = self.snap(x1 - x0 + 1.0), 0.0
            if x1 + dx > self.sc.layout.width:  # no room on the right: put the copy below
                dx, dy = 0.0, -self.snap(y1 - y0 + 1.0)
        else:
            dx, dy = self.snap(at[0] - (x0 + x1) / 2), self.snap(at[1] - (y0 + y1) / 2)
        new_refs: list = []

        def change():
            ids: dict[str, str] = {}
            sc, L = self.sc, self.sc.layout
            for kind, data in items:
                d = copy.deepcopy(data)
                d["x"] += dx
                d["y"] += dy
                if kind == "machine":
                    nid = next_id(d["id"], [m.id for m in sc.machines])
                    ids[d["id"]], d["id"] = nid, nid
                    sc.machines.append(Machine(**d))
                    new_refs.append(("machine", nid))
            for kind, data in items:
                d = copy.deepcopy(data)
                d["x"] += dx
                d["y"] += dy
                if kind == "area":
                    d["id"] = next_id(d["id"], [a.id for a in L.wip_areas])
                    d["machines"] = [ids[m] for m in d["machines"] if m in ids]  # feeds the copied machines only
                    L.wip_areas.append(WipArea(**d))
                    new_refs.append(("area", d["id"]))
                elif kind == "obstacle":
                    L.obstacles.append(Rect(**d))
                    new_refs.append(("obstacle", len(L.obstacles) - 1))

        if self.apply(change, self.layout_tab, self.logistics_tab, redraw=True):
            self.select(new_refs, show=False)
            ui.notify(f"Pasted {len(new_refs)} object(s)", timeout=1200)

    def delete_selected(self) -> None:
        refs = [r for r in self.sel if r[0] in ("machine", "area", "obstacle", "conveyor")]
        if not refs:
            if self.sel:
                ui.notify("IN and OUT can only be moved (arrival streams: Process ▸ Arrivals).", timeout=2000)
            return
        dropped: list[str] = []

        def change():
            sc, L = self.sc, self.sc.layout
            for kind, key in refs:
                if kind == "machine":
                    dropped.extend(self._unlink_machine(key))
            for kind, key in refs:
                if kind == "machine":
                    m = self.machine(key)
                    if sum(x.type == m.type for x in sc.machines) == 1 and any(
                            op.machine_type == m.type for p in sc.products for op in p.routing):
                        raise ValueError(f"{key} is the last {m.type} machine and {m.type} is in a routing - "
                                         "change the routing first")
                    sc.machines.remove(m)
                elif kind == "area":
                    L.wip_areas = [a for a in L.wip_areas if a.id != key]
                    for p in sc.products:
                        p.sink = None if p.sink == key else p.sink
                elif kind == "conveyor":
                    L.conveyors = [c for c in L.conveyors if c.id != key]
            for i in sorted((k for kind, k in refs if kind == "obstacle"), reverse=True):
                del L.obstacles[i]

        if self.apply(change, self.layout_tab, self.logistics_tab, redraw=True):
            self.select([], show=False)
            ui.notify(f"Deleted {len(refs)} object(s)" + (f"; also removed {', '.join(dropped)}" if dropped else ""),
                      timeout=2500)

    def _unlink_machine(self, mid: str) -> list[str]:
        """Remove references to a machine that is about to be deleted; returns what else was removed."""
        sc, L, out = self.sc, self.sc.layout, []
        for a in L.wip_areas:
            if mid in a.machines:
                a.machines.remove(mid)
        gone = [c.id for c in L.conveyors if mid in (c.start, c.end)]
        L.conveyors = [c for c in L.conveyors if c.id not in gone]
        out += [f"conveyor {c}" for c in gone]
        n = len(sc.transport)
        sc.transport = [r for r in sc.transport if r.start != mid]
        if len(sc.transport) < n:
            out.append(f"{n - len(sc.transport)} transport rule(s)")
        gone = [su.item for su in sc.supplies if su.machine == mid]
        sc.supplies = [su for su in sc.supplies if su.machine != mid]
        out += [f"supply {g}" for g in gone]
        for p in sc.products:
            p.sink = None if p.sink == mid else p.sink
        return out

    def rotate_selected(self, deg: float) -> None:
        ms = [self.obj_of(r) for r in self.sel if r[0] == "machine"]
        if not ms:
            ui.notify("Select a machine to rotate.", timeout=1200)
            return
        for m in ms:
            m.rotation = snap_rotation(m.rotation + deg)
        self.after_move([("machine", m.id) for m in ms])
        if self.sc.layout.conveyors:
            self.redraw()

    def nudge(self, dx: float, dy: float) -> None:
        refs = [r for r in self.sel if r[0] in MOVABLE]
        if not refs:
            return
        self.move_refs(refs, dx, dy)
        if any(r[0] in ("source", "sink") for r in refs):
            self.process_tab.refresh()
        self.after_move(refs)

    def _items(self):
        out = []
        for ref in self.sel:
            if ref[0] in ("machine", "area", "obstacle"):
                o = self.obj_of(ref)
                if o is not None:
                    out.append((ref, o, *self._cbox(ref, o)))
        return out

    def align(self, mode: str) -> None:
        items = self._items()
        if len(items) < 2:
            return
        first = items[0]
        for ref, o, cx, cy, hw, hh in items:
            if mode == "left":
                cx = min(i[2] - i[4] for i in items) + hw
            elif mode == "right":
                cx = max(i[2] + i[4] for i in items) - hw
            elif mode == "hcenter":
                cx = first[2]
            elif mode == "bottom":
                cy = min(i[3] - i[5] for i in items) + hh
            elif mode == "top":
                cy = max(i[3] + i[5] for i in items) - hh
            elif mode == "vcenter":
                cy = first[3]
            self._set_center(ref, o, cx, cy)
        self.after_move([i[0] for i in items])

    def distribute(self, axis: str) -> None:
        """Equal gaps between the objects along x or y; the outer two stay where they are."""
        items = self._items()
        if len(items) < 3:
            ui.notify("Select at least three objects to distribute.", timeout=1500)
            return
        k, hk = (2, 4) if axis == "x" else (3, 5)
        items.sort(key=lambda i: i[k])
        lo = items[0][k] - items[0][hk]
        hi = items[-1][k] + items[-1][hk]
        gap = (hi - lo - sum(2 * i[hk] for i in items)) / (len(items) - 1)
        pos = lo
        for ref, o, cx, cy, hw, hh in items:
            half = hw if axis == "x" else hh
            c = round((pos + half) * 100) / 100
            self._set_center(ref, o, c if axis == "x" else cx, c if axis == "y" else cy)
            pos += 2 * half + gap
        self.after_move([i[0] for i in items])

    # ------------------------------------------------------------ model check (warnings button)
    @ui.refreshable_method
    def issue_menu(self) -> None:
        if not self.issues:
            ui.item_label("No problems found").props("header").classes("text-green-700")
            return
        n_err = sum(map(is_error, self.issues))
        head = (f"{n_err} error(s) stop the run, " if n_err else "") + f"{len(self.issues) - n_err} warning(s)"
        ui.item_label(f"Model check: {head} - click to show").props("header").classes("font-bold text-slate-700")
        for w in self.issues:
            err = is_error(w)
            with ui.menu_item(on_click=lambda w=w: self.goto_issue(w)).classes(
                    "min-h-0 py-1" + (" bg-red-50" if err else "")):
                with ui.item_section().props("avatar").classes("min-w-0 pr-2"):
                    ui.icon("block" if err else "warning", size="xs").classes(
                        "text-red-700" if err else "text-orange-600")
                ui.item_section(str(w)).classes("text-xs " + ("text-red-900 font-medium" if err else "text-red-800"))

    def update_issue_ui(self) -> None:
        n = len(self.issues)
        n_err = sum(map(is_error, self.issues))
        self.warn_badge.set_text(str(n))
        self.warn_badge.set_visibility(n > 0)
        self.warn_badge.props(f"color={'red' if n_err else 'orange'}")
        self.warn_btn.props(f"text-color={'red-8' if n_err else 'orange-8' if n else 'green-8'}")
        self.warn_btn.props(f"icon={'block' if n_err else 'report_problem'}")
        self.issue_menu.refresh()
        self.issue_list.refresh()

    def goto_issue(self, w) -> None:
        ref = getattr(w, "ref", None)
        if not ref:
            return
        kind, key = ref
        if kind in MOVABLE + ("conveyor",):
            if self.obj_of(ref) is None:
                return
            self.select([ref])
            self.focus_ref(ref)
        elif kind == "product":
            self.exp_open["products"] = True
            self.focus = ("product", key)
            self.process_tab.refresh()
            self.show_tab("Process")
            ui.run_javascript(f"setTimeout(() => document.querySelector('.fsm-prod-{_css(key)}')?.scrollIntoView("
                              "{block: 'center', behavior: 'smooth'}), 150)")
        elif kind == "calendar":
            self.exp_open["calendars"] = True
            self.process_tab.refresh()
            self.show_tab("Process")
        elif kind in ("rule", "mover"):
            self.exp_open["transport"] = True
            self.focus = (kind, key)
            self.logistics_tab.refresh()
            self.show_tab("Logistics")
            ui.run_javascript(f"setTimeout(() => document.querySelector('.fsm-{kind}-{_css(key)}')?.scrollIntoView("
                              "{block: 'center', behavior: 'smooth'}), 150)")


def _css(key) -> str:
    """An id as a safe CSS class suffix."""
    return "".join(ch if ch.isalnum() else "_" for ch in str(key))
