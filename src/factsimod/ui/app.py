"""NiceGUI app: 2.5D layout editor + simulation replay + results.

Run:  factsimod-ui scenarios/toy_line.json [port]      (or: python -m factsimod.ui.app ...)

One class, FactsimodApp, assembled from mixins - one file per area of the screen:
  app.py            page layout, state (scenario, selection, undo/redo, unsaved mark), keyboard
  filemenu.py       New / Open / Save / Save as, Excel import-export, downloads, help
  tools.py          view tools (select, place machine, draw area / wall / belt, measure), multi-select,
                    copy / paste, align, rotate, nudge, right-click menu, drag & drop
  tab_layout.py     Layout tab: properties of the selection, floor, machines, walls, IN / OUT
  tab_process.py    Process tab: products & routings, machine types, assembly (BOM), arrivals, workers
  tab_logistics.py  Logistics tab: WIP areas, conveyors, material handling
  tab_run.py        Run tab (settings, background run with progress / cancel, model check) + Results tab
  tables.py         Tables dialog: times (product × machine), machines and arrivals as editable grids
  playback.py       play bar: play / pause / scrub / follow / live WIP chips
  scene_view.py 3D drawing - panels.py editor widgets - charts.py plots - replay.py event-log replay
Keyboard: see the help dialog (?) - Space play, R run, Ctrl+Z / Ctrl+Y undo / redo, Ctrl+S save ...
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from nicegui import events, ui

from factsimod.layout.paths import PathService
from factsimod.layout.validate import Issue, schema_issues, validate_layout
from factsimod.scenario.models import Machine, Scenario, WipArea
from factsimod.ui import files
from factsimod.ui.filemenu import FileMenu
from factsimod.ui.history import History
from factsimod.ui.playback import Playback
from factsimod.ui.scene_view import SceneView
from factsimod.ui.tab_layout import LayoutTab
from factsimod.ui.tab_logistics import LogisticsTab
from factsimod.ui.tab_process import ProcessTab
from factsimod.ui.tab_run import RunTab
from factsimod.ui.tables import Tables
from factsimod.ui.tools import TOOL_KEYS, Tools

HEADER_H = 52
TABS = [("Layout", "space_dashboard"), ("Process", "account_tree"), ("Logistics", "local_shipping"),
        ("Run", "play_circle"), ("Results", "insights")]

CSS = """
.fsm-side .q-tab-panels { flex: 1 1 0; min-height: 0; }
.fsm-side .q-tab-panels > .q-panel { height: 100%; overflow-y: auto; }
.fsm-side .q-tab { padding: 0 6px; min-height: 44px; }
.fsm-side .q-tab__label { font-size: 12px; }
.fsm-side .q-expansion-item__container > .q-item { min-height: 40px; }
.fsm-tool.q-btn { min-width: 34px; }
.fsm-scene.fsm-nolabels > div > div:not([style*="--fsm-keep"]) { display: none !important; }
.fsm-scene.fsm-hide-machines > div > div[style*="--fsm-l-machines"],
.fsm-scene.fsm-hide-areas > div > div[style*="--fsm-l-areas"],
.fsm-scene.fsm-hide-logistics > div > div[style*="--fsm-l-logistics"],
.fsm-scene.fsm-hide-floor > div > div[style*="--fsm-l-floor"] { display: none !important; }
.fsm-splitter { width: 6px; flex: none; cursor: col-resize; background: transparent; }
.fsm-splitter:hover, .fsm-splitter.drag { background: #cbd5e1; }
.fsm-flow { display: flex; flex-wrap: wrap; align-items: center; gap: 2px; font-size: 11px; }
.fsm-flow span.chip { padding: 0 6px; border-radius: 10px; background: #e8eef6; color: #334155; }
.fsm-flow span.end { background: #334155; color: #fff; }
.fsm-flow span.kit { background: #ede7f6; color: #4527a0; }
"""

JS = """<script>
(function () {
  const typing = () => { const el = document.activeElement;
    return el && (["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName) || el.isContentEditable); };
  document.addEventListener("keydown", (e) => {
    if (typing()) return;
    const k = e.code, mod = e.ctrlKey || e.metaKey;
    if (k === "Space" || (mod && ["KeyS", "KeyD", "KeyA", "KeyZ", "KeyY"].includes(k))) e.preventDefault();
    if (k.startsWith("Arrow") && window.__fsmSel) e.preventDefault();
  });
  // drag the bar left of the side panel to make it wider / narrower (kept in the browser)
  const sideW = (w) => { const side = document.querySelector(".fsm-side"); if (!side) return;
    w = Math.max(340, Math.min(w, window.innerWidth * 0.7));
    side.style.width = w + "px"; side.style.maxWidth = "70vw"; return w; };
  let drag = null;
  document.addEventListener("pointerdown", (e) => {
    const bar = e.target.closest(".fsm-splitter"); if (!bar) return;
    drag = bar; bar.classList.add("drag"); bar.setPointerCapture(e.pointerId); e.preventDefault();
  });
  document.addEventListener("pointermove", (e) => { if (drag) sideW(window.innerWidth - e.clientX); });
  document.addEventListener("pointerup", (e) => {
    if (!drag) return; drag.classList.remove("drag"); drag = null;
    const side = document.querySelector(".fsm-side");
    if (side) localStorage.setItem("fsmSideW", parseInt(side.style.width));
    window.dispatchEvent(new Event("resize"));
  });
  const keep = () => { const w = +localStorage.getItem("fsmSideW"); if (w) sideW(w); };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => setTimeout(keep, 300));
  else setTimeout(keep, 300);
  window.addEventListener("beforeunload", (e) => {
    if (window.__fsmDirty) { e.preventDefault(); e.returnValue = ""; }
  });
  // a left click that ended a drag (orbit, pan, moving an object) is not a click
  let ld = null;
  document.addEventListener("pointerdown", (e) => {
    if (e.button === 0 && e.target.closest(".fsm-scene")) ld = [e.clientX, e.clientY];
  }, true);
  document.addEventListener("click", (e) => {
    if (!ld || !e.target.closest(".fsm-scene")) return;
    const moved = Math.hypot(e.clientX - ld[0], e.clientY - ld[1]) > 5; ld = null;
    if (moved) e.stopPropagation();
  }, true);
  // right click without dragging (right-drag pans the view) -> "fsmctx" event on the scene + menu anchor
  let rd = null;
  document.addEventListener("pointerdown", (e) => {
    if (e.button === 2 && e.target.closest(".fsm-scene")) rd = [e.clientX, e.clientY];
  }, true);
  document.addEventListener("pointerup", (e) => {
    if (e.button !== 2 || !rd) return;
    const [x0, y0] = rd; rd = null;
    if (Math.hypot(e.clientX - x0, e.clientY - y0) > 6) return;
    const host = document.querySelector(".fsm-scene"); if (!host) return;
    const box = host.parentElement, anchor = box.querySelector(".fsm-ctx-anchor"), r = box.getBoundingClientRect();
    if (anchor) { anchor.style.left = (e.clientX - r.left) + "px"; anchor.style.top = (e.clientY - r.top) + "px"; }
    host.querySelector("canvas").dispatchEvent(new MouseEvent("fsmctx",
      { bubbles: true, clientX: e.clientX, clientY: e.clientY, button: 2 }));
  }, true);
})();
</script>"""


class FactsimodApp(FileMenu, Tools, Playback, LayoutTab, ProcessTab, LogisticsTab, RunTab, Tables):
    def __init__(self, folder: Path, path: Path | None, sc: Scenario | None = None) -> None:
        self.folder = folder
        self.path = path
        self.sc = sc if sc is not None else Scenario.load(path)
        self.saved_dump = self.sc.model_dump_json() if (sc is None or path is None) else ""  # new blank = pristine
        self.history = History(self.sc.model_dump_json())
        self.replay = None
        self.t = 0.0
        self.speed = 5.0
        self.playing = False
        self.sel: list[tuple[str, str | int]] = []  # [(kind, key)], first = primary
        self.view: SceneView | None = None
        self.last_k: dict | None = None
        self.last_rep: dict | None = None
        self.baseline: dict | None = None
        self.follow_id: str | None = None
        self.exp_open: dict[str, bool] = {}  # remembered open / closed state of the expansions
        self.issues: list[str] = []
        self._pending: float | None = None  # time of the last edit not yet in the undo history
        self._check_due = True
        self._unsaved_js: bool | None = None
        self.tool = "select"
        self.tool_state: dict = {}
        self.place_type = self.sc.machine_types[0].id if self.sc.machine_types else None
        self.clipboard: list[tuple[str, dict]] = []
        self.running = False
        self.cancel_run = False
        self.progress = 0.0
        self.tab = "Layout"
        self.focus: tuple | None = None  # object a warning pointed at (highlighted in its list)
        self.last_floor: tuple[float, float] | None = None
        self.run_at = None  # when the shown results were simulated (results file name / Info sheet)
        self._autosaved = time.monotonic()  # last autosave (or start)

    # ================================================================ page
    def build(self) -> None:
        ui.add_css(CSS)
        ui.query("body").classes("bg-slate-100")
        ui.query(".nicegui-content").classes("p-0 gap-0")
        self.build_header()
        with ui.row().classes("w-full no-wrap gap-0 items-stretch").style(f"height: calc(100vh - {HEADER_H}px)"):
            with ui.column().classes("h-full flex-1 min-w-0 gap-2 p-2 no-wrap"):
                with ui.element("div").classes("relative w-full flex-1 min-h-0 rounded-lg overflow-hidden shadow"):
                    self.view = SceneView(self.sc, on_drag_end=self.on_drag_end, on_click=self.on_scene_click)
                    self.view.build()
                    self.build_toolbar()
                self.build_transport()
            self.splitter = ui.element("div").classes("fsm-splitter").tooltip("Drag to resize the side panel")
            self.side = ui.column().classes("fsm-side h-full w-[440px] min-w-[340px] max-w-[48vw] bg-white "
                                            "shadow-lg gap-0 no-wrap")
            with self.side:
                self.build_side()
        ui.keyboard(on_key=self.on_key, ignore=["input", "select", "textarea"])
        ui.add_body_html(JS)
        ui.timer(0.05, self.tick)
        ui.timer(0.3, self.housekeeping)
        self.check_layout()
        self.update_title()
        self.offer_recovery()

    # ================================================================ autosave
    def autosave(self, force: bool = False) -> None:
        """Keep unsaved edits in a hidden file beside the scenario every minute (valid models only), so a
        closed browser or a stopped server does not lose them; removed once the file is saved."""
        now = time.monotonic()
        if not force and now - self._autosaved < 60:
            return
        self._autosaved = now
        p = files.autosave_path(self.folder, self.path)
        if not self.unsaved:
            p.unlink(missing_ok=True)
            return
        if not schema_issues(self.sc):
            try:
                p.write_text(self.sc.model_dump_json(indent=1), encoding="utf-8")
            except OSError:
                pass

    def offer_recovery(self) -> None:
        p = files.autosave_path(self.folder, self.path)
        if not p.is_file() or (self.path and self.path.is_file() and p.stat().st_mtime <= self.path.stat().st_mtime):
            return
        try:
            sc = Scenario.model_validate_json(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if sc.model_dump_json() == self.sc.model_dump_json():
            p.unlink(missing_ok=True)
            return
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))
        with ui.dialog() as dlg, ui.card().classes("w-[440px]"):
            ui.label("Unsaved changes found").classes("text-lg font-bold")
            ui.label(f"Edits to {self.path.name if self.path else 'a new scenario'} from {when} were not saved "
                     "(the browser or the app was closed). Recover them?").classes("text-sm")
            with ui.row().classes("w-full justify-end gap-1"):
                ui.button("Discard", on_click=lambda: (p.unlink(missing_ok=True), dlg.close())).props(
                    "flat no-caps color=negative")
                ui.button("Recover", icon="restore", on_click=lambda: (dlg.close(), self.set_scenario(sc),
                                                                        ui.notify("Recovered - save to keep it.",
                                                                                  type="positive"))
                          ).props("no-caps color=primary")
        dlg.open()

    def build_header(self) -> None:
        with ui.header().classes("items-center bg-slate-800 py-0 px-3 gap-2 no-wrap").style(f"height:{HEADER_H}px"):
            ui.icon("factory").classes("text-2xl text-amber-400")
            ui.label("factsimod").classes("text-lg font-bold whitespace-nowrap")
            with ui.row().classes("items-center gap-1 no-wrap min-w-0"):
                self.title = ui.label("").classes("text-sm opacity-80 truncate max-w-[220px]")
                self.dot = ui.icon("circle").classes("text-[9px] text-amber-400").tooltip("Unsaved changes")
            self.build_file_menu()
            self.undo_btn = ui.button(icon="undo", on_click=self.undo).props("flat round dense color=white"
                                                                              ).tooltip("Undo (Ctrl+Z)")
            self.redo_btn = ui.button(icon="redo", on_click=self.redo).props("flat round dense color=white"
                                                                              ).tooltip("Redo (Ctrl+Y)")
            ui.button("Tables", icon="table_view", on_click=self.tables_dialog).props(
                "flat dense no-caps color=white").tooltip("Edit times, machines and arrivals as tables")
            ui.space()
            self.stale = ui.badge("Model changed - re-run", color="orange").classes("whitespace-nowrap")
            self.stale.set_visibility(False)
            with ui.row().classes("items-center gap-1 no-wrap") as self.run_box:
                self.run_progress = ui.linear_progress(value=0, show_value=False, color="light-green-5"
                                                       ).classes("w-28").props("rounded size=8px")
                self.cancel_btn = ui.button("Cancel", icon="stop", on_click=self.cancel_simulation
                                            ).props("flat dense color=white no-caps")
            self.run_box.set_visibility(False)
            self.run_btn = ui.button("Run simulation", icon="play_arrow",
                                     on_click=self.start_run
                                     ).props("color=positive no-caps").tooltip("Shortcut: R")
            ui.button(icon="view_sidebar", on_click=self.toggle_side).props("flat round dense color=white"
                                                                           ).tooltip("Show / hide the side panel")
            ui.button(icon="help_outline", on_click=self.show_help).props("flat round dense color=white")

    def build_side(self) -> None:
        with ui.tabs(value=self.tab, on_change=self.on_tab).props("dense no-caps align=justify active-color=primary"
                                                                   ).classes("w-full text-slate-600") as tabs:
            for name, icon in TABS:
                ui.tab(name, icon=icon)
        self.tabs = tabs
        with ui.tab_panels(tabs, value=self.tab).classes("w-full bg-slate-50"):
            with ui.tab_panel("Layout").classes("p-2 gap-2"):
                self.layout_tab()
            with ui.tab_panel("Process").classes("p-2 gap-2"):
                self.process_tab()
            with ui.tab_panel("Logistics").classes("p-2 gap-2"):
                self.logistics_tab()
            with ui.tab_panel("Run").classes("p-2 gap-2"):
                self.run_tab()
            with ui.tab_panel("Results").classes("p-2 gap-2"):
                self.results_box = ui.column().classes("w-full gap-2")
                with self.results_box:
                    ui.label("No results yet - run the simulation (R).").classes("text-gray-500")

    def on_tab(self, e) -> None:
        self.tab = e.value

    def show_tab(self, name: str) -> None:
        self.tab = name
        self.tabs.set_value(name)
        if not self.side.visible:
            self.side.set_visibility(True)
            self.splitter.set_visibility(True)

    def toggle_side(self) -> None:
        self.side.set_visibility(not self.side.visible)
        self.splitter.set_visibility(self.side.visible)
        ui.timer(0.3, self.view.fit, once=True)  # the view changed shape: fit the floor again

    def refresh_tabs(self) -> None:
        self.layout_tab.refresh()
        self.process_tab.refresh()
        self.logistics_tab.refresh()
        self.run_tab.refresh()

    def exp(self, key: str, label: str, icon: str, default: bool = False, caption: str | None = None) -> ui.expansion:
        """An expansion that remembers whether the user left it open (panels are rebuilt on undo)."""
        return ui.expansion(label, icon=icon, caption=caption, value=self.exp_open.get(key, default),
                            on_value_change=lambda e: self.exp_open.__setitem__(key, e.value)
                            ).classes("w-full bg-white rounded-lg border border-slate-200")

    # ================================================================ state
    def dirty(self) -> None:
        """Universal edit hook: results no longer match, undo step + model check are due."""
        self._pending = time.monotonic()
        self._check_due = True
        if self.replay is not None:
            self.stale.set_visibility(True)

    def layout_changed(self) -> None:
        self.dirty()

    def housekeeping(self) -> None:
        """Every 0.3 s: commit the undo step once the user paused, run the model check, update marks."""
        now = time.monotonic()
        if self._pending is not None and now - self._pending > 0.5:
            self._pending = None
            cur = self.sc.model_dump_json()
            if not schema_issues(self.sc):  # undo only ever restores valid models
                self.history.commit(cur)
            self.update_title(cur)
        if self._check_due and (self._pending is None or now - self._pending > 0.4):
            self._check_due = False
            self.check_layout()
        if self.running:
            self.run_progress.set_value(self.progress)
        self.autosave()

    def update_title(self, cur: str | None = None) -> None:
        cur = cur or self.sc.model_dump_json()
        unsaved = self.path is None or cur != self.saved_dump
        self.title.text = self.path.name if self.path else f"{self.sc.name} (not saved yet)"
        self.dot.set_visibility(unsaved)
        self.undo_btn.set_enabled(self.history.can_undo or self._pending is not None)
        self.redo_btn.set_enabled(self.history.can_redo)
        if unsaved != self._unsaved_js:
            self._unsaved_js = unsaved
            ui.run_javascript(f"window.__fsmDirty = {'true' if unsaved else 'false'}")

    @property
    def unsaved(self) -> bool:
        return self.path is None or self.sc.model_dump_json() != self.saved_dump

    def undo(self) -> None:
        state = self.history.undo(self.sc.model_dump_json())
        self._pending = None
        if state is None:
            ui.notify("Nothing to undo", timeout=1000)
            return
        self.restore(state)
        ui.notify("Undone", timeout=700)

    def redo(self) -> None:
        state = self.history.redo(self.sc.model_dump_json())
        self._pending = None
        if state is None:
            ui.notify("Nothing to redo", timeout=1000)
            return
        self.restore(state)
        ui.notify("Redone", timeout=700)

    def restore(self, state: str) -> None:
        """Replace the scenario by a snapshot and rebuild every view of it."""
        self.set_scenario(Scenario.model_validate_json(state))

    def set_scenario(self, sc: Scenario, keep_selection: bool = True) -> None:
        self.sc = sc
        self.view.sc = sc
        self.cancel_tool()
        self.sel = [r for r in self.sel if self.obj_of(r) is not None] if keep_selection else []
        if self.place_type not in {t.id for t in sc.machine_types}:
            self.place_type = sc.machine_types[0].id if sc.machine_types else None
        self.view.redraw()
        self.view.select(self.sel_viz())
        self.slider.props(f"max={sc.run.horizon}")
        if self.replay is not None:
            self.stale.set_visibility(True)
            self.render()
        self.refresh_tabs()
        self.refresh_toolbar()
        self._check_due = True
        self.update_title()

    def apply(self, change, *refresh, redraw: bool = False) -> bool:
        """Run `change()`; if it makes the scenario invalid (an error that was not there before), roll back
        and explain. Refresh the given refreshable panels and (optionally) redraw the 3D view afterwards."""
        snap = self.sc.model_copy(deep=True)  # rollback needs no validation (an old error must not block)
        before = set(map(str, schema_issues(self.sc)))
        try:
            change()
            new = [str(w) for w in schema_issues(self.sc) if str(w) not in before]
            msg = new[0] if new else None
        except Exception as ex:  # noqa: BLE001 - every failure is shown and rolled back
            msg = str(ex)
        if msg:
            self.set_scenario(snap)
            ui.notify(f"Not possible: {msg}", type="warning", multi_line=True)
            return False
        for r in refresh:
            r.refresh()
        if redraw:
            self.redraw()
        self.dirty()
        return True

    def redraw(self) -> None:
        """Redraw the static 3D view (after geometry changes), keep selection and tool previews."""
        self.view.redraw()
        self.view.select(self.sel_viz())
        self.redraw_tool_overlay()
        if self.replay is not None:
            self.render()
        self.layout_changed()

    def check_layout(self) -> None:
        try:
            self.issues = validate_layout(self.sc)
        except Exception as ex:  # noqa: BLE001
            self.issues = [Issue(f"Model check failed: {ex}")]
        self.update_issue_ui()

    # ================================================================ selection
    def obj_of(self, ref):
        """The live scenario object behind a selection reference, or None."""
        kind, key = ref
        sc = self.sc
        try:
            if kind == "machine":
                return next(m for m in sc.machines if m.id == key)
            if kind == "area":
                return next(a for a in sc.layout.wip_areas if a.id == key)
            if kind == "obstacle":
                return sc.layout.obstacles[key]
            if kind == "conveyor":
                return next(c for c in sc.layout.conveyors if c.id == key)
            if kind == "source":
                return sc.arrivals[key]
            if kind == "sink":
                return sc.run
        except (StopIteration, IndexError, TypeError):
            return None
        return None

    def sel_viz(self) -> list:
        out = []
        ps = None
        for ref in self.sel:
            o = self.obj_of(ref)
            if o is None:
                continue
            if ref[0] == "source":
                out.append(("point", o.source_x, o.source_y))
            elif ref[0] == "sink":
                out.append(("point", o.sink_x, o.sink_y))
            elif ref[0] == "conveyor":
                ps = ps or PathService(self.sc)
                out.append(("path", ps.conveyor_points(o)))
            else:
                out.append(o)
        return out

    def select(self, refs, toggle: bool = False, show: bool = True) -> None:
        if toggle:
            new = list(self.sel)
            for r in refs:
                if r in new:
                    new.remove(r)
                else:
                    new.append(r)
        else:
            new = list(refs)
        self.sel = [r for r in dict.fromkeys(new) if self.obj_of(r) is not None]
        self.view.select(self.sel_viz())
        self.props_panel.refresh()
        self.machine_list.refresh()
        ui.run_javascript(f"window.__fsmSel = {'true' if self.sel else 'false'}")
        if show and self.sel:
            self.show_tab("Layout")

    def select_obj(self, obj) -> None:
        """Select a scenario object (Machine / WipArea) - used by the list rows."""
        if isinstance(obj, Machine):
            self.select([("machine", obj.id)])
        elif isinstance(obj, WipArea):
            self.select([("area", obj.id)])

    def machine(self, mid: str) -> Machine:
        return next(m for m in self.sc.machines if m.id == mid)

    def area(self, aid: str) -> WipArea:
        return next(a for a in self.sc.layout.wip_areas if a.id == aid)

    def product(self, pid: str):
        return next(p for p in self.sc.products if p.id == pid)

    # ================================================================ keyboard
    def on_key(self, e: events.KeyEventArguments) -> None:
        a = e.action
        if not a.keydown:
            return
        code = e.key.code
        ctrl = e.modifiers.ctrl or e.modifiers.meta
        if ctrl:
            if a.repeat:
                return
            if code == "KeyZ":
                self.redo() if e.modifiers.shift else self.undo()
            elif code == "KeyY":
                self.redo()
            elif code == "KeyS":
                self.save()
            elif code == "KeyC":
                self.copy_sel()
            elif code == "KeyV":
                self.paste()
            elif code == "KeyD":
                self.duplicate_sel()
            elif code == "KeyA":
                self.select([("machine", m.id) for m in self.sc.machines], show=False)
            return
        if e.key.is_cursorkey:
            if self.sel:
                step = 2.0 if e.modifiers.shift else self.sc.layout.cell
                dx = {"ArrowLeft": -step, "ArrowRight": step}.get(code, 0.0)
                dy = {"ArrowDown": -step, "ArrowUp": step}.get(code, 0.0)
                self.nudge(dx, dy)
            return
        if a.repeat:
            return
        if code == "Space":
            self.toggle_play()
        elif code == "KeyR":
            self.start_run()
        elif code == "Home":
            self.seek(0)
        elif code == "Escape":
            self.escape()
        elif code in ("Delete", "Backspace"):
            self.delete_selected()
        elif code == "KeyT":
            self.rotate_selected(90)
        elif code == "KeyF":
            self.view.fit()
        elif code == "KeyL":
            self.toggle_labels()
        elif code in TOOL_KEYS:
            self.set_tool(TOOL_KEYS[code])

    def escape(self) -> None:
        if self.tool != "select" or self.tool_state:
            self.set_tool("select")
        elif self.follow_id:
            self.follow_sel.set_value("Off")
        else:
            self.select([], show=False)


def main() -> None:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "scenarios/toy_line.json").resolve()
    folder = path.parent

    @ui.page("/")
    def index(scenario: str | None = None, new: str | None = None) -> None:
        p = path
        if scenario:
            found = files.resolve(folder, scenario)
            if found is None:
                ui.notify(f"'{scenario}' is not a scenario in {folder.name}/ - opened {path.name}", type="warning")
            else:
                p = found
        if new:
            FactsimodApp(folder, None, files.blank_scenario()).build()
        else:
            FactsimodApp(folder, p).build()

    ui.run(title="factsimod", reload=False, port=int(sys.argv[2]) if len(sys.argv) > 2 else 8080,
           favicon="🏭")


if __name__ in {"__main__", "__mp_main__"}:
    main()
