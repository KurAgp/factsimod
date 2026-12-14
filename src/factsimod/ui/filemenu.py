"""File menu: New / Open / Save / Save as, Excel import (opens as a new, unsaved file) and export,
template and format guide, results download, help. Files live in one scenario folder."""
from __future__ import annotations

import hashlib
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import pandas as pd
from nicegui import events, ui

from factsimod.layout.validate import schema_issues
from factsimod.scenario.excel_io import (
    FORMAT,
    ExcelFormatError,
    export_excel,
    import_excel,
    write_template,
)
from factsimod.scenario.models import Scenario
from factsimod.ui import files

HELP = """
**Editing the layout** (tools above the view, or keys)
- **V** select & move: click selects, **Shift+click** adds / removes, drag moves (the whole selection),
  arrow keys nudge (Shift = 2 m), **T** rotates a machine 90°, **Del** deletes, **Ctrl+C / Ctrl+V / Ctrl+D**
  copy / paste / duplicate, **Ctrl+A** selects all machines. Several selected: align / distribute in *Layout*.
- **M** place machines by clicking the floor (pick the type next to the tools) · **A** WIP area and **W** wall:
  click two corners · **B** conveyor: click a station, the bends, then the end station · **D** measure: straight and
  walking distance.
- **Right click** (without dragging) opens a menu for the object or the floor spot. Right-drag pans, left-drag
  orbits, the wheel zooms towards the cursor, **Z** zooms to an area (click two corners), **F** fits the
  floor, **L** shows / hides the labels (the label button also switches them by kind).

**Tabs**: *Layout* (properties of the selection, floor size, machines, walls, IN / OUT) · *Process* (products &
routings, assembly, machine types, arrivals, workers) · *Logistics* (WIP areas, conveyors, material handling) ·
*Run* (settings, model check) · *Results*.

**Model check**: the warning button (top right of the view) and the *Run* tab list problems; click one to jump
to the object. Red **errors** stop the run - e.g. a wall that closes the way between two stations (open a gap
of at least 1 m, or move it). Orange warnings only inform.

**Files**: New / Open / Save (**Ctrl+S**) / Save as in the *File* menu. Excel import opens as a new, unsaved
file. Unsaved changes show a dot next to the file name; the browser warns before leaving the page.
**Ctrl+Z / Ctrl+Y** undo / redo every edit.

**Entering data**: a value that breaks a rule turns the field red and is not taken. Times have a unit picker
(s / min / h / d). **Tables** (header) edits times (product × machine), machines and arrivals as rows; cells
take `4`, `30 s`, `3 - 5`, `3 / 4 / 6`, `exp 4`, `4 ± 1`. Unsaved edits are autosaved every minute.

**Simulation**: **R** runs in the background (progress + Cancel in the header). **Space** play / pause, **Home**
rewind, click a part to follow it, **Esc** stops a tool, following or the selection.
Results: KPIs, WIP over time, areas / belts / assembly / transport tables, pin a baseline to compare layouts.
"""


class FileMenu:
    def build_file_menu(self) -> None:
        self.uploader = ui.upload(on_upload=self.on_upload, auto_upload=True).props("accept=.xlsx,.json"
                                                                                    ).classes("hidden")
        with ui.button("File", icon="folder_open").props("flat dense no-caps color=white"):
            with ui.menu():
                ui.menu_item("New", on_click=self.new_file)
                ui.menu_item("Open…", on_click=self.open_dialog)
                ui.menu_item("Save   (Ctrl+S)", on_click=self.save)
                ui.menu_item("Save as…", on_click=self.save_as_dialog)
                ui.separator()
                ui.menu_item("Import Excel / JSON… (opens as new file)",
                             on_click=lambda: self.uploader.run_method("pickFiles"))
                ui.menu_item("Export to Excel", on_click=self.export)
                ui.menu_item("Download empty template (with example)", on_click=self.download_template)
                ui.menu_item("Excel format guide", on_click=self.show_format_guide)
                ui.separator()
                ui.menu_item("Download results (.xlsx)", on_click=self.download_results)

    # ------------------------------------------------------------ open / new / save
    def confirm_discard(self, then) -> None:
        """Run `then()` - after asking, if there are unsaved changes."""
        if not self.unsaved:
            then()
            return
        with ui.dialog() as dlg, ui.card().classes("w-[420px]"):
            ui.label("Unsaved changes").classes("text-lg font-bold")
            name = self.path.name if self.path else self.sc.name
            ui.label(f"{name} has changes that are not saved.").classes("text-sm")
            with ui.row().classes("w-full justify-end gap-1"):
                ui.button("Cancel", on_click=dlg.close).props("flat no-caps")
                ui.button("Discard changes", on_click=lambda: (dlg.close(), then())).props("flat no-caps color=negative")
                if self.path is not None:
                    ui.button("Save, then continue", on_click=lambda: (self.save(), dlg.close(), then())
                              ).props("no-caps color=primary")
        dlg.open()

    def open_scenario(self, sc: Scenario, path: Path | None, pristine: bool = False) -> None:
        """Make `sc` the document of this page (from a file when `path` is given)."""
        self.path = path
        dump = sc.model_dump_json()
        self.saved_dump = dump if (path is not None or pristine) else ""
        self.history.reset(dump)
        self._pending = None
        self.replay, self.playing, self.last_k, self.last_rep, self.baseline = None, False, None, None, None
        self.play_btn.props("icon=play_arrow")
        self.follow_sel.set_options(["Off"], value="Off")
        self.stale.set_visibility(False)
        self.set_scenario(sc, keep_selection=False)
        self.view.clear_dynamic()
        self.results_box.clear()
        with self.results_box:
            ui.label("No results yet - run the simulation (R).").classes("text-gray-500")
        self.view.fit()
        ui.navigate.history.replace(f"/?scenario={quote(path.name)}" if path else "/?new=1")
        self.update_title()

    def new_file(self) -> None:
        """Start from a blank model or a small working example (serial, assembly, transport)."""
        with ui.dialog() as dlg, ui.card().classes("w-[460px] max-w-[95vw]"):
            ui.label("New scenario").classes("text-lg font-bold")
            ui.label("Start from a small working model and change it step by step.").classes(
                "text-xs text-gray-500")
            for key, (label, make) in files.TEMPLATES.items():
                ui.button(label, icon="add_box" if key == "blank" else "factory", on_click=lambda make=make, label=label: (
                    dlg.close(), self.confirm_discard(lambda: (
                        self.open_scenario(make(), None, pristine=True),
                        ui.notify(f"New: {label}. Save as… to name it.")))
                )).props("flat no-caps align=left").classes("w-full")
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dlg.close).props("flat no-caps")
        dlg.open()

    def open_path(self, p: Path) -> None:
        try:
            sc = Scenario.load(p)
        except Exception as ex:  # noqa: BLE001
            ui.notify(f"Cannot open {p.name}: {ex}", type="negative", multi_line=True)
            return
        self.open_scenario(sc, p)
        ui.notify(f"Opened {p.name}", type="positive", timeout=1200)

    def open_dialog(self) -> None:
        rows = files.list_scenarios(self.folder)
        with ui.dialog() as dlg, ui.card().classes("w-[560px] max-w-[95vw]"):
            with ui.row().classes("w-full items-center"):
                ui.label("Open scenario").classes("text-lg font-bold")
                ui.space()
                ui.button(icon="close", on_click=dlg.close).props("flat round dense")
            ui.label(f"Folder: {self.folder}").classes("text-xs text-gray-500")
            with ui.scroll_area().classes("w-full h-[50vh] border rounded"):
                with ui.list().props("dense separator").classes("w-full"):
                    for r in rows:
                        cur = self.path is not None and r["path"].resolve() == self.path.resolve()
                        with ui.item(on_click=lambda r=r: (dlg.close(), self.confirm_discard(
                                lambda: self.open_path(r["path"])))).classes("bg-blue-50" if cur else ""):
                            with ui.item_section().props("avatar"):
                                ui.icon("description").classes("text-slate-500")
                            with ui.item_section():
                                ui.item_label(r["name"] + ("  (open)" if cur else "")).classes("font-semibold")
                                ui.item_label(f"{r['modified']:%Y-%m-%d %H:%M} · {r['size_kb']:.0f} kB").props("caption")
            with ui.row().classes("w-full justify-end gap-1"):
                ui.button("Upload .json / .xlsx…", icon="upload", on_click=lambda: (
                    dlg.close(), self.uploader.run_method("pickFiles"))).props("flat no-caps")
                ui.button("New", icon="note_add", on_click=lambda: (dlg.close(), self.new_file())).props("flat no-caps")
        dlg.open()

    def _savable(self) -> bool:
        """A file with invalid values could not be opened again - fix them first."""
        bad = schema_issues(self.sc)
        if bad:
            ui.notify(f"Not saved - {bad[0]}" + (f" (+{len(bad) - 1} more in Run ▸ Model check)" if len(bad) > 1
                                                  else ""), type="negative", multi_line=True, timeout=8000)
            self.goto_issue(bad[0])
        return not bad

    def save(self) -> None:
        if not self._savable():
            return
        if self.path is None:
            self.save_as_dialog()
            return
        cur = self.sc.model_dump_json()
        self.sc.save(self.path)
        self.saved_dump = cur
        files.autosave_path(self.folder, None).unlink(missing_ok=True)  # a new file saved: its copy is done
        self.autosave(force=True)  # nothing unsaved now: removes this file's copy
        self.history.commit(cur)
        self._pending = None
        self.update_title(cur)
        ui.notify(f"Saved {self.path.name}", type="positive", timeout=1200)

    def save_as_dialog(self) -> None:
        if not self._savable():
            return
        stem = self.path.stem if self.path else self.sc.name
        with ui.dialog() as dlg, ui.card().classes("w-[440px]"):
            ui.label("Save scenario as").classes("text-lg font-bold")
            ui.label(f"Folder: {self.folder}").classes("text-xs text-gray-500")
            name = ui.input("File name", value=files.free_name(self.folder, stem)).props(
                "autofocus dense outlined suffix=.json").classes("w-full")
            msg = ui.label("").classes("text-xs text-red-600")

            def do_save(force: bool = False) -> None:
                fn = files.clean_name(name.value)
                if fn is None:
                    msg.text = "Use letters, digits, space, - _ . (max 60 characters)"
                    return
                p = (self.folder / fn).resolve()
                if p.exists() and p != (self.path.resolve() if self.path else None) and not force:
                    msg.text = f"{fn} already exists."
                    over.set_visibility(True)
                    return
                self.sc.name = Path(fn).stem
                self.path = p
                dlg.close()
                self.save()
                ui.navigate.history.replace(f"/?scenario={quote(fn)}")

            name.on("keydown.enter", lambda: do_save())
            with ui.row().classes("w-full justify-end gap-1"):
                ui.button("Cancel", on_click=dlg.close).props("flat no-caps")
                over = ui.button("Overwrite", on_click=lambda: do_save(True)).props("flat no-caps color=negative")
                over.set_visibility(False)
                ui.button("Save", icon="save", on_click=lambda: do_save()).props("no-caps color=primary")
        dlg.open()

    async def on_upload(self, e: events.UploadEventArguments) -> None:
        fname = e.file.name or "import"
        data = await e.file.read()
        e.sender.reset()
        stem = Path(fname).stem
        if fname.lower().endswith(".json"):
            try:
                sc = Scenario.model_validate_json(data)
            except Exception as ex:  # noqa: BLE001
                ui.notify(f"Not a valid scenario file: {str(ex)[:300]}", type="negative", multi_line=True)
                return
        else:
            p = Path(tempfile.gettempdir()) / "factsimod_import.xlsx"
            p.write_bytes(data)
            try:
                sc = import_excel(p, base=self.sc)
            except ExcelFormatError as ex:
                with ui.dialog() as dlg, ui.card():
                    ui.label("Import failed").classes("text-lg font-bold text-red-700")
                    ui.label(str(ex)).classes("whitespace-pre-line")
                    ui.label("Nothing was changed.").classes("text-xs text-gray-500")
                    with ui.row():
                        ui.button("Format guide", on_click=lambda: (dlg.close(), self.show_format_guide())).props("flat")
                        ui.button("Close", on_click=dlg.close).props("flat")
                dlg.open()
                return
            except Exception as ex:  # noqa: BLE001 - unexpected problem: still tell the user
                ui.notify(f"Import failed: {ex}", type="negative", multi_line=True)
                return
        sc.name = files.free_name(self.folder, stem)

        def go():
            self.open_scenario(sc, None)
            ui.notify(f"Imported {fname} as a new file - use Save as… to keep it "
                      "(sheets that were missing kept the values of the previous model).", type="positive",
                      multi_line=True)
        self.confirm_discard(go)

    # ------------------------------------------------------------ Excel / downloads
    def export(self) -> None:
        p = Path(tempfile.gettempdir()) / f"{self.sc.name}.xlsx"
        export_excel(self.sc, p)
        ui.download(p)

    def download_template(self) -> None:
        p = Path(tempfile.gettempdir()) / "factsimod_template.xlsx"
        write_template(p)
        ui.download(p)

    def show_format_guide(self) -> None:
        cols = [{"name": n, "label": n.capitalize(), "field": n, "align": "left"}
                for n in ("column", "required", "type", "unit", "description")]
        with ui.dialog() as dlg, ui.card().classes("w-[900px] max-w-[95vw]"):
            with ui.row().classes("w-full items-center"):
                ui.label("Excel workbook format").classes("text-lg font-bold")
                ui.space()
                ui.button("Download template", icon="download", on_click=self.download_template).props("dense")
                ui.button(icon="close", on_click=dlg.close).props("flat round dense")
            ui.markdown("One sheet per object; **sheet and column names must match** (case is ignored). "
                        "Units: metres, minutes, metres/minute. Distributions use four columns "
                        "`<prefix>_kind, _a, _b, _c` with kind = `const | exp | uniform | tri | normal | lognormal`. "
                        "Optional sheets that are missing keep what the app has (layout, obstacles, areas, belts, run). "
                        "The template contains a *Guide* sheet with this table; hover a header for help.")
            with ui.scroll_area().classes("h-[60vh] w-full"):
                for sheet, (req, purpose, cs) in FORMAT.items():
                    with ui.expansion(f"{sheet}  ·  {'required' if req else 'optional'}",
                                      icon="table_chart" if req else "table_rows", value=req).classes("w-full"):
                        ui.label(purpose).classes("text-xs text-gray-600")
                        rows = [{"column": c.name, "required": "yes" if c.required else "", "type": c.kind,
                                 "unit": c.unit, "description": c.desc} for c in cs]
                        ui.table(columns=cols, rows=rows).props("dense flat wrap-cells").classes("w-full")
        dlg.open()

    def show_help(self) -> None:
        with ui.dialog() as dlg, ui.card().classes("w-[680px] max-w-[95vw]"):
            with ui.row().classes("w-full items-center"):
                ui.label("Quick help").classes("text-lg font-bold")
                ui.space()
                ui.button(icon="close", on_click=dlg.close).props("flat round dense")
            with ui.scroll_area().classes("h-[65vh] w-full"):
                ui.markdown(HELP).classes("text-sm")
        dlg.open()

    def _run_info(self, at: datetime) -> list[tuple[str, object]]:
        """What the results belong to - scenario, file name, settings, program version and a fingerprint."""
        from factsimod import __version__
        sc = self.replay.res.scenario
        try:
            commit = subprocess.run(["git", "describe", "--always", "--dirty"], cwd=Path(__file__).parent,
                                    capture_output=True, text=True, timeout=3, check=False).stdout.strip() or "-"
        except (OSError, subprocess.SubprocessError):
            commit = "-"
        r = sc.run
        return [("scenario", sc.name), ("file", self.path.name if self.path else "(not saved)"),
                ("simulated at", f"{at:%Y-%m-%d %H:%M}"), ("horizon [min]", r.horizon), ("warm-up [min]", r.warmup),
                ("seed", r.seed), ("replications", r.replications),
                ("scenario fingerprint", hashlib.sha1(sc.model_dump_json().encode()).hexdigest()[:12]),
                ("program version", __version__), ("program commit", commit)]

    def download_results(self) -> None:
        if not (self.replay and self.last_k):
            ui.notify("Run the simulation first.", type="warning")
            return
        k = self.last_k
        at = self.run_at or datetime.now()
        p = Path(tempfile.gettempdir()) / f"{files.safe_stem(self.sc.name)}_{at:%Y%m%d-%H%M}_results.xlsx"
        scal = {key: v for key, v in k.items() if not isinstance(v, dict)}
        mach = pd.DataFrame({"utilisation": k["machine_utilisation"], "blocked": k["machine_blocked"],
                             "down": k["machine_downtime"], "operator_away": k.get("machine_away", {}),
                             "waits_not_ready": k.get("machine_not_ready", {}),
                             "available": k.get("machine_available", {}),
                             "utilisation_of_available": k.get("machine_utilisation_available", {})})
        mach["mean_wait_min"] = pd.Series(k.get("wait_mean_by_machine", {}))
        for key, col in (("availability", "oee_availability"), ("performance", "oee_performance"),
                         ("quality", "oee_quality"), ("oee", "oee")):
            mach[col] = pd.Series({m_: v[key] for m_, v in (k.get("oee") or {}).items()})
        for key in ("sole", "shifting"):
            mach[f"bottleneck_{key}"] = pd.Series({m_: v[key] for m_, v in
                                                   (k.get("bottleneck") or {}).get("machines", {}).items()})
        if k.get("machine_maintenance"):
            mach["maintenance"] = pd.Series(k["machine_maintenance"])
        log = self.replay.res.log.to_frame()
        log["attrs"] = log["attrs"].astype(str)
        wip = pd.DataFrame({"t": self.replay.wip_t, "parts_in_system": self.replay.wip_n})
        with pd.ExcelWriter(p) as xw:
            pd.DataFrame(self._run_info(at), columns=["item", "value"]).to_excel(xw, sheet_name="Info", index=False)
            pd.DataFrame(scal.items(), columns=["kpi", "value"]).to_excel(xw, sheet_name="KPIs", index=False)
            mach.to_excel(xw, sheet_name="Machines", index_label="machine")
            if k.get("wip_areas"):
                pd.DataFrame(k["wip_areas"]).T.to_excel(xw, sheet_name="WipAreas", index_label="area")
            if k.get("conveyors"):
                pd.DataFrame(k["conveyors"]).T.to_excel(xw, sheet_name="Conveyors", index_label="conveyor")
            tr = k.get("transport") or {}
            if tr.get("legs"):
                pd.DataFrame(tr["legs"]).T.to_excel(xw, sheet_name="TransportLegs", index_label="leg")
            if tr.get("movers"):
                pd.DataFrame(tr["movers"]).T.to_excel(xw, sheet_name="Movers", index_label="mover")
            if tr.get("tasks"):
                pd.DataFrame(tr["tasks"]).T.to_excel(xw, sheet_name="Tasks", index_label="priority")
            if tr.get("people"):
                pd.DataFrame(tr["people"]).T.to_excel(xw, sheet_name="People", index_label="worker")
            if k.get("breaks"):
                pd.DataFrame(k["breaks"]).T.to_excel(xw, sheet_name="Breaks", index_label="calendar")
            if k.get("generators"):
                pd.DataFrame({g: {**{kk: vv for kk, vv in v.items() if kk != "made_by_product"},
                                  **{f"made_{pp}": n for pp, n in v["made_by_product"].items()}}
                              for g, v in k["generators"].items()}).T.to_excel(xw, sheet_name="Generators",
                                                                              index_label="machine")
            if k.get("amounts"):
                am = k["amounts"]
                pd.DataFrame([{"attribute": n, "output": am["output"][n], "output_per_hour": am["output_per_hour"][n],
                               "scrap": am["scrap"][n], "scrap_share": am["scrap_share"][n],
                               **{f"balance_{x}": v for x, v in am["balance"][n].items()},
                               **{f"output_{pp}": v.get(n, 0.0) for pp, v in am["output_by_product"].items()},
                               **{f"scrap_{mm}": v.get(n, 0.0) for mm, v in am["scrap_by_machine"].items()},
                               **{f"scrap_of_{pp}": v.get(n, 0.0) for pp, v in am["scrap_by_product"].items()},
                               **({"recycled": am["recycled"][n]} if "recycled" in am else {})}
                              for n in am["attrs"]]).to_excel(xw, sheet_name="Amounts", index=False)
                if am.get("bins"):
                    pd.DataFrame({m: {"bins": v["bins"], "bins_per_hour": v["bins_per_hour"], "recycled": v["recycled"],
                                      **{f"in_bin_end_{a}": x for a, x in v["in_bin_end"].items()}}
                                  for m, v in am["bins"].items()}).T.to_excel(xw, sheet_name="ScrapBins",
                                                                             index_label="machine")
            if k.get("supplies"):
                pd.DataFrame([{**{kk: vv for kk, vv in v.items() if kk != "by_mover"},
                               **{f"deliveries_{m}": n for m, n in v["by_mover"].items()}}
                              for v in k["supplies"].values()]).to_excel(xw, sheet_name="Supplies", index=False)
            if k.get("assembly"):
                pd.DataFrame([{"product": pid, "kits": v["kits"], "made": v["made"], "component": c, **cv}
                              for pid, v in k["assembly"].items() for c, cv in v["components"].items()]
                             ).to_excel(xw, sheet_name="Assembly", index=False)
            if k.get("orders"):
                pd.DataFrame(k["orders"]).T.to_excel(xw, sheet_name="Orders", index_label="order")
            if k.get("routing"):
                pd.DataFrame([{"product": p_, **{kk: vv for kk, vv in v.items() if kk != "moves"},
                               "moves": ", ".join(f"{x} {n}" for x, n in v["moves"].items())}
                              for p_, v in k["routing"].items()]).to_excel(xw, sheet_name="Rework", index=False)
            if k.get("cost"):
                c = k["cost"]
                rows = [(key, "", c[key]) for key in ("machines", "people", "vehicles", "material", "wip_holding",
                                                      "total", "per_part")]
                rows += [(f"{grp[3:]}", ent, v) for grp in ("by_machine", "by_people", "by_vehicle", "by_material")
                         for ent, v in c[grp].items()]
                abc = k.get("abc") or {}
                rows += [("abc", key, abc[key]) for key in ("finished", "unfinished", "support", "unallocated")
                         if key in abc]
                pd.DataFrame(rows, columns=["item", "of", "cost"]).to_excel(xw, sheet_name="Cost", index=False)
                abc_rows = [{"object": kind, "id": key, "finished": g["units"], "abc_unit_cost": g["unit_cost"],
                             **{f"unit_{a}": v for a, v in g["unit_activities"].items()}, "abc_cost": g["cost"],
                             "wip_wait_per_unit": g["unit_wait"], "average_per_part": abc.get("average_per_part")}
                            for kind, grp in (("product", "products"), ("order", "orders"))
                            for key, g in abc.get(grp, {}).items()]
                if abc_rows:
                    pd.DataFrame(abc_rows).to_excel(xw, sheet_name="ABC", index=False)
            wip.to_excel(xw, sheet_name="WIP", index=False)
            log.to_excel(xw, sheet_name="EventLog", index=False)
        ui.download(p)
