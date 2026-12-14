"""The model as editable tables in a large dialog - processing times (product × machine), machines and
arrival streams. Filter and sort in every column; a block copied from Excel can be pasted into the times.

Cells hold the same short texts the editors show ('4 min', '3 - 5 min', 'exp 4', '4 ± 1'); every change goes
through `apply` (validated, undoable) and the table is redrawn from the model afterwards."""
from __future__ import annotations

from nicegui import ui

from factsimod.ui.panels import dist_from_text, dist_text

ALL = "(all products)"
GRID = {"defaultColDef": {"filter": True, "floatingFilter": True, "resizable": True, "sortable": True,
                          "minWidth": 90},
        "stopEditingWhenCellsLoseFocus": True, "singleClickEdit": True}


def _num(v, cast=float, empty=None):
    s = str(v if v is not None else "").strip().replace(",", ".")
    return empty if s == "" else cast(float(s))


class Tables:
    def tables_dialog(self) -> None:
        with ui.dialog() as dlg, ui.card().classes("w-[95vw] max-w-[1500px] h-[88vh] gap-1 no-wrap"):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Tables").classes("text-lg font-bold")
                ui.label("Click a cell to edit · Enter to keep · filter / sort in the headers · Ctrl+Z undoes"
                         ).classes("text-xs text-gray-500 ml-2")
                ui.space()
                ui.button(icon="close", on_click=dlg.close).props("flat round dense")
            with ui.tabs(value="Times").props("dense no-caps align=left") as tabs:
                ui.tab("Times", icon="schedule")
                ui.tab("Machines", icon="precision_manufacturing")
                ui.tab("Arrivals", icon="login")
            with ui.tab_panels(tabs, value="Times").classes("w-full flex-1 min-h-0"):
                with ui.tab_panel("Times").classes("p-1 gap-1 h-full"):
                    self._times_table()
                with ui.tab_panel("Machines").classes("p-1 gap-1 h-full"):
                    self._machine_table()
                with ui.tab_panel("Arrivals").classes("p-1 gap-1 h-full"):
                    self._arrival_table()
        dlg.on("hide", lambda: (self.refresh_tabs(), self.redraw()))
        dlg.open()

    # ------------------------------------------------------------ product × machine times
    def _time_rows(self) -> list[dict]:
        sc = self.sc
        rows = [{"product": ALL, "_pid": None,
                 **{f"m{k}": dist_text(m.default_time, m.rate_attr) if m.default_time else "" for k, m in
                    enumerate(sc.machines)}, **{f"m{k}_ok": True for k in range(len(sc.machines))}}]
        for p in sc.products:
            used = {op.machine_type for op in p.routing}
            if not used:
                continue
            row = {"product": p.id, "_pid": p.id}
            for k, m in enumerate(sc.machines):
                ok = m.type in used
                own = m.process_time.get(p.id)
                row[f"m{k}"] = dist_text(own, m.rate_attr) if ok and own else ""
                row[f"m{k}_d"] = dist_text(m.default_time, m.rate_attr) if ok and m.default_time and not own else ""
                row[f"m{k}_ok"] = ok
            rows.append(row)
        return rows

    def _times_table(self) -> None:
        sc = self.sc
        ui.label(f"Row '{ALL}' = the machine's time for every product; a product row = its own time there "
                 "(grey = it uses the machine's time; empty a cell to go back to it). Grey cells: the product "
                 "does not visit that machine type. Write 4, 30 s, 2 h, 3 - 5, 3 / 4 / 6, exp 4, 4 ± 1."
                 ).classes("text-xs text-gray-500")
        cols = [{"field": "product", "headerName": "Product", "pinned": "left", "editable": False}]
        for k, m in enumerate(sc.machines):
            f = f"m{k}"
            cols.append({"field": f, "headerName": f"{m.id} ({m.type}{', rate' if m.rate_attr else ''})",
                         ":editable": f"p => p.data.{f}_ok",
                         ":valueFormatter": f"p => p.value || (p.data.{f}_d ? '= ' + p.data.{f}_d : '')",
                         ":cellStyle": f"p => !p.data.{f}_ok ? {{background: '#f1f5f9'}} : "
                                       f"(p.value ? null : {{color: '#94a3b8'}})"})
        grid = ui.aggrid({**GRID, "columnDefs": cols, "rowData": self._time_rows()}).classes("w-full flex-1")

        def changed(e) -> None:
            a = e.args
            k, txt, pid = int(a["colId"][1:]), str(a.get("newValue") or "").strip(), a["data"]["_pid"]
            m = sc.machines[k]
            if pid is None and not txt:
                ui.notify(f"{m.id} needs a time for all products (a product row may be empty).", type="warning")
            else:
                self.apply(lambda: self._set_time(m, pid, txt))
            grid.options["rowData"] = self._time_rows()
            grid.update()
        grid.on("cellValueChanged", changed)

        with ui.expansion("Paste from Excel", icon="content_paste").classes("w-full border rounded"):
            ui.label("Copy a block in Excel: first row = machine ids, first column = product ids (or 'all' for "
                     "every product); each cell a time as above. Empty cells are skipped.").classes(
                "text-xs text-gray-500")
            box = ui.textarea(placeholder="product\tCUT-1\tSEW-1\nall\t3 - 4\t4\nA\t\t5 ± 1").props(
                "outlined dense").classes("w-full font-mono")

            def paste() -> None:
                n, errs = self._paste_times(box.value or "")
                if errs:
                    ui.notify(f"Not pasted - {len(errs)} problem(s): " + "; ".join(errs[:4]), type="warning",
                              multi_line=True, timeout=8000)
                    return
                grid.options["rowData"] = self._time_rows()
                grid.update()
                ui.notify(f"{n} time(s) set.", type="positive")
            ui.button("Apply", icon="check", on_click=paste).props("dense no-caps")

    def _set_time(self, m, pid: str | None, txt: str) -> None:
        if pid is None:
            m.default_time = dist_from_text(txt, rate=bool(m.rate_attr))
        elif txt:
            m.process_time[pid] = dist_from_text(txt, rate=bool(m.rate_attr))
        else:
            m.process_time.pop(pid, None)

    def _paste_times(self, text: str) -> tuple[int, list[str]]:
        """Set the times of a tab-separated block (header: machine ids; first column: product or 'all') in
        one undo step. Nothing is changed when any cell is wrong."""
        sc = self.sc
        lines = [ln.split("\t") for ln in text.strip("\n").splitlines() if ln.strip()]
        if len(lines) < 2:
            return 0, ["paste a header row and at least one product row"]
        by_id = {m.id: m for m in sc.machines}
        prods = {p.id for p in sc.products}
        heads = [h.strip() for h in lines[0][1:]]
        errs = [f"unknown machine '{h}'" for h in heads if h and h not in by_id]
        todo = []
        for r in lines[1:]:
            pid = r[0].strip()
            key = None if pid.lower() in ("all", "*", ALL) else pid
            if key is not None and key not in prods:
                errs.append(f"unknown product '{pid}'")
                continue
            for h, cell in zip(heads, r[1:]):
                if h in by_id and cell.strip():
                    try:
                        dist_from_text(cell, rate=bool(by_id[h].rate_attr))
                        todo.append((by_id[h], key, cell.strip()))
                    except ValueError as ex:
                        errs.append(f"{pid} / {h}: {ex}")
        if errs:
            return 0, errs
        ok = self.apply(lambda: [self._set_time(m, key, cell) for m, key, cell in todo])
        return (len(todo), []) if ok else (0, ["the model would not be valid"])

    # ------------------------------------------------------------ machines
    def _machine_rows(self) -> list[dict]:
        def d(x, rate=None):
            return dist_text(x, rate) if x else ""
        return [{"id": m.id, "type": m.type, "x": m.x, "y": m.y, "capacity": m.capacity,
                 "buffer": m.queue_capacity if m.queue_capacity is not None else "",
                 "time": d(m.default_time, m.rate_attr), "setup": d(m.setup_time), "mtbf": d(m.mtbf),
                 "mttr": d(m.mttr), "calendar": m.calendar or "", "generator": "yes" if m.generator else ""}
                for m in self.sc.machines]

    def _machine_table(self) -> None:
        sc = self.sc
        ui.label("Times as in the editors (empty setup / MTBF / MTTR = none; MTBF and MTTR go together). "
                 "Buffer empty = unlimited.").classes("text-xs text-gray-500")
        sel = {"cellEditor": "agSelectCellEditor"}
        cols = [{"field": "id", "headerName": "Machine", "pinned": "left", "editable": False},
                {"field": "type", "headerName": "Type", "editable": True, **sel,
                 "cellEditorParams": {"values": [t.id for t in sc.machine_types]}},
                {"field": "x", "headerName": "x [m]", "editable": True},
                {"field": "y", "headerName": "y [m]", "editable": True},
                {"field": "capacity", "headerName": "Parallel jobs", "editable": True},
                {"field": "buffer", "headerName": "Input buffer", "editable": True},
                {"field": "time", "headerName": "Processing time", "editable": True},
                {"field": "setup", "headerName": "Setup time", "editable": True},
                {"field": "mtbf", "headerName": "MTBF", "editable": True},
                {"field": "mttr", "headerName": "MTTR", "editable": True},
                {"field": "calendar", "headerName": "Calendar", "editable": True, **sel,
                 "cellEditorParams": {"values": ["", *[c.id for c in sc.calendars]]}},
                {"field": "generator", "headerName": "Generator", "editable": False}]
        grid = ui.aggrid({**GRID, "columnDefs": cols, "rowData": self._machine_rows()}).classes("w-full flex-1")

        def changed(e) -> None:
            a = e.args
            m = next(x for x in sc.machines if x.id == a["data"]["id"])
            col, v = a["colId"], a.get("newValue")
            rate = bool(m.rate_attr)

            def opt_dist(txt):
                return dist_from_text(txt) if str(txt or "").strip() else None
            setters = {
                "type": lambda: setattr(m, "type", v),
                "x": lambda: setattr(m, "x", _num(v)), "y": lambda: setattr(m, "y", _num(v)),
                "capacity": lambda: setattr(m, "capacity", _num(v, int)),
                "buffer": lambda: setattr(m, "queue_capacity", _num(v, int)),
                "time": lambda: setattr(m, "default_time", dist_from_text(v, rate=rate)),
                "setup": lambda: setattr(m, "setup_time", opt_dist(v)),
                "mtbf": lambda: setattr(m, "mtbf", opt_dist(v)), "mttr": lambda: setattr(m, "mttr", opt_dist(v)),
                "calendar": lambda: setattr(m, "calendar", v or None)}
            if col in setters:
                self.apply(lambda: self._check_machine(m, setters[col]), redraw=col in ("type", "x", "y"))
            grid.options["rowData"] = self._machine_rows()
            grid.update()
        grid.on("cellValueChanged", changed)

    @staticmethod
    def _check_machine(m, setter) -> None:
        setter()
        if m.capacity < 1 or (m.queue_capacity is not None and m.queue_capacity < 1):
            raise ValueError(f"{m.id}: parallel jobs and input buffer must be ≥ 1")

    # ------------------------------------------------------------ arrivals
    def _arrival_rows(self) -> list[dict]:
        return [{"k": k, "product": a.product, "iat": dist_text(a.interarrival),
                 "quantity": a.quantity if a.quantity is not None else "", "order": a.order or "",
                 "release": a.start, "due": a.due if a.due is not None else ""}
                for k, a in enumerate(self.sc.arrivals)]

    def _arrival_table(self) -> None:
        sc = self.sc
        ui.label("Release and due in minutes from the run start. Quantity empty = no limit; an order needs a "
                 "quantity.").classes("text-xs text-gray-500")
        cols = [{"field": "k", "headerName": "#", "editable": False, "maxWidth": 70, "pinned": "left"},
                {"field": "product", "headerName": "Product", "editable": True, "cellEditor": "agSelectCellEditor",
                 "cellEditorParams": {"values": [p.id for p in sc.products if not p.assembled]}},
                {"field": "iat", "headerName": "Time between arrivals", "editable": True},
                {"field": "quantity", "headerName": "Quantity", "editable": True},
                {"field": "order", "headerName": "Order id", "editable": True},
                {"field": "release", "headerName": "Release [min]", "editable": True},
                {"field": "due", "headerName": "Due [min]", "editable": True}]
        grid = ui.aggrid({**GRID, "columnDefs": cols, "rowData": self._arrival_rows()}).classes("w-full flex-1")

        def changed(e) -> None:
            a_ = e.args
            arr = sc.arrivals[int(a_["data"]["k"])]
            col, v = a_["colId"], a_.get("newValue")
            setters = {
                "product": lambda: setattr(arr, "product", v),
                "iat": lambda: setattr(arr, "interarrival", dist_from_text(v)),
                "quantity": lambda: setattr(arr, "quantity", _num(v, int)),
                "order": lambda: setattr(arr, "order", str(v).strip() or None if v is not None else None),
                "release": lambda: setattr(arr, "start", _num(v, empty=0.0)),
                "due": lambda: setattr(arr, "due", _num(v))}
            if col in setters:
                self.apply(setters[col], redraw=col == "product")
            grid.options["rowData"] = self._arrival_rows()
            grid.update()
        grid.on("cellValueChanged", changed)
