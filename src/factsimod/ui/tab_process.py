"""Process tab: products & routings, assembly (BOM), machine types, arrivals (demand), workers & skills."""
from __future__ import annotations

from nicegui import ui

from factsimod.scenario.edit import delete_product, duplicate_product, flow, type_usage
from factsimod.scenario.models import (
    Arrival,
    Calendar,
    Dist,
    MachineType,
    Operation,
    Product,
    WorkerPool,
    attrs_from_text,
    attrs_to_text,
    goto_to_text,
    hhmm,
)
from factsimod.ui.panels import color_button, dist_editor, dist_text, mark, num, schema_error, time_field

PART_COLORS = ["#f2a541", "#4caf50", "#e91e63", "#00acc1", "#8d6e63", "#7e57c2", "#c0ca33", "#26a69a"]
TYPE_COLORS = ["#5b8def", "#8e6bd8", "#e8735a", "#3fb68b", "#d6a537", "#4fb3c8", "#c45b9b", "#7a8b99"]


class ProcessTab:
    @ui.refreshable_method
    def process_tab(self) -> None:
        sc = self.sc
        with self.exp("products", "Products & routings", "route", default=True, caption=f"{len(sc.products)} products"):
            self.product_list()
        with self.exp("bom", "Assembly (BOM)", "merge_type",
                      caption=f"{sum(p.assembled for p in sc.products)} assembled products"):
            ui.label("Combine parts into a new product: identical parts (6 × A), different parts (2 A + 1 B), from any "
                     "machine or line, multi-level. Output per kit > 1 splits (1 carton → 6 units). Components go to "
                     "the assembly machine after their own routing.").classes("text-xs text-gray-500")
            self.bom_list()
        with self.exp("types", "Machine types", "category", caption=f"{len(sc.machine_types)} types"):
            self.type_list()
        with self.exp("arrivals", "Arrivals (demand)", "login", caption=f"{len(sc.arrivals)} streams"):
            self.arrival_list()
        with self.exp("workers", "Workers & skills", "engineering", caption=f"{len(sc.workers)} pools"):
            self.worker_list()
        with self.exp("calendars", "Shifts & breaks", "schedule", caption=f"{len(sc.calendars)} calendars"):
            self.calendar_list()

    # ------------------------------------------------------------ products & routings
    def _flow_html(self, pid: str) -> str:
        parts = flow(self.sc, pid)
        out = []
        for k, s in enumerate(parts):
            cls = "end" if s in ("SOURCE", "SINK") or s.startswith("→") else "kit" if s.startswith("kit ") else ""
            out.append(f'<span class="chip {cls}">{s.removeprefix("→ ")}</span>')
        return '<div class="fsm-flow">' + " › ".join(out) + "</div>"

    @ui.refreshable_method
    def product_list(self) -> None:
        sc = self.sc
        types = [t.id for t in sc.machine_types]
        skills = sorted({s_ for w in sc.workers for s_ in w.all_skills})
        focus = getattr(self, "focus", None)
        for p in sc.products:
            ring = " ring-2 ring-amber-400" if focus == ("product", p.id) else ""
            with ui.card().classes(f"w-full p-2 gap-1 shadow-none border fsm-prod-{_css(p.id)}{ring}"):
                with ui.row().classes("w-full items-center no-wrap gap-2"):
                    color_button(p.color, lambda c, p=p: (setattr(p, "color", c), self.dirty()), "Part colour")
                    ui.label(p.id).classes("font-bold text-sm")
                    tag = "assembled" if p.assembled else "purchased" if not p.routing else ""
                    if tag:
                        ui.badge(tag, color="deep-purple-2" if p.assembled else "blue-grey-3").props("outline")
                    n_arr = sum(a.product == p.id for a in sc.arrivals)
                    bins = sc.bin_machines(p.id)
                    if not p.assembled:
                        ui.label(f"{n_arr} arrival stream(s)" if n_arr else f"full scrap bins of {', '.join(bins)}"
                                 if bins else "no arrivals").classes(
                            "text-xs " + ("text-gray-500" if n_arr or bins or sc.parent_of(p.id) else "text-red-600"))
                    ui.space()
                    ui.button(icon="content_copy", on_click=lambda p=p: self.duplicate_product(p.id)).props(
                        "flat dense round size=sm").tooltip("Duplicate (routing, times, arrivals)")
                    ui.button(icon="edit", on_click=lambda p=p: self.rename_dialog("product", p.id)).props(
                        "flat dense round size=sm").tooltip("Rename")
                    ui.button(icon="delete", on_click=lambda p=p: self.apply(
                        lambda: delete_product(sc, p.id), self.process_tab)).props(
                        "flat dense round size=sm color=negative").tooltip("Delete product (and its arrivals)")
                ui.html(self._flow_html(p.id))
                if p.assembled:
                    per = sc.amounts_of(p.id)
                    if per:
                        ui.label("Per part ≈ " + " · ".join(f"{k} {v:.4g}" for k, v in per.items())
                                 + " (from its kit)").classes("text-xs text-gray-600")
                else:
                    ui.input("Amounts per part", value=attrs_to_text(p.attrs), placeholder="e.g. kg=40; m=12"
                             ).props("dense outlined").classes("w-full").on(
                        "blur", lambda e, p=p: self._cal_text(p, "attrs", e.sender.value, attrs_from_text,
                                                              self.product_list, "kg=40; m=12")).tooltip(
                        "Optional amounts one part carries (kg, m, litres ...): machines can work at a rate per "
                        "minute of one of them, steps can lose a share as scrap, results show output in them")
                    num("Cost per part", p, "cost", self.dirty, min=0).tooltip(
                        "Material / purchase cost of one part entering the system (Results ▸ Cost)")
                has_amounts = bool(sc.attr_names(p.id))
                for i, op in enumerate(p.routing):
                    self._step_rows(p, i, op, types, skills, has_amounts)
                with ui.row().classes("w-full no-wrap gap-1"):
                    ui.select(types, label="+ add step", on_change=lambda e, p=p: e.value and self.apply(
                        lambda: p.routing.append(Operation(machine_type=e.value)), self.product_list)
                              ).props("dense outlined options-dense").classes("flex-1")
                    if sc.parent_of(p.id) is None:
                        exits = {"": "OUT (sink)", **{m.id: m.id for m in sc.machines if not m.generator},
                                 **{a.id: f"area {a.id}" for a in sc.layout.wip_areas}}
                        ui.select(exits, value=p.sink or "", label="Leaves at",
                                  on_change=lambda e, p=p: self.apply(lambda: setattr(p, "sink", e.value or None),
                                                                      self.product_list)
                                  ).props("dense outlined options-dense").classes("w-32").tooltip(
                            "Where its parts leave the system after the last step (e.g. scrap at a recycling area)")
        with ui.expansion("New product", icon="add").classes("w-full"):
            name = ui.input("Product name", value=self._free_name("P")).props("dense outlined").classes("w-full")
            first = ui.select(types, value=types[0] if types else None, label="First step (machine type)"
                              ).props("dense outlined").classes("w-full")
            iat = ui.number("Arrives every [min] (exponential mean)", value=10, min=0.1).props("dense outlined"
                                                                                                ).classes("w-full")
            ui.button("Create", icon="add", on_click=lambda: self.add_product(name.value, first.value, iat.value)
                      ).props("dense no-caps")

    def _step_rows(self, p: Product, i: int, op: Operation, types: list, skills: list, has_amounts: bool) -> None:
        """One routing step on two lines: machine type, worker, move / remove; then its time on the
        machines of that type (editable here), scrap and rework."""
        locked = p.assembled and i == 0
        with ui.column().classes("w-full gap-0 pl-1 border-l-2 border-slate-200"):
            with ui.row().classes("w-full items-center no-wrap gap-1"):
                ui.label(f"{i + 1}.").classes("text-xs text-gray-500 w-4")
                ui.select(types, value=op.machine_type, label="assembly on" if locked else "machine type",
                          on_change=lambda e, op=op: self.apply(lambda: setattr(op, "machine_type", e.value),
                                                                self.product_list)
                          ).props("dense outlined options-dense").classes("flex-1 min-w-0")
                ui.select({"": "no worker", **{s_: s_ for s_ in skills}}, value=op.skill or "", label="worker",
                          on_change=lambda e, op=op: self.apply(lambda: setattr(op, "skill", e.value or None))
                          ).props("dense outlined options-dense").classes("w-32").tooltip(
                    "A worker with this skill must come to the machine for the operation")
                ui.button(icon="arrow_upward", on_click=lambda: self._move_step(p, i, -1)).props(
                    "flat dense round size=sm" + (" disable" if i == 0 or (p.assembled and i == 1) or locked else ""))
                ui.button(icon="arrow_downward", on_click=lambda: self._move_step(p, i, 1)).props(
                    "flat dense round size=sm" + (" disable" if locked or i == len(p.routing) - 1 else ""))
                ui.button(icon="close", on_click=lambda: self.apply(lambda: p.routing.pop(i), self.product_list)
                          ).props("flat dense round size=sm" + (" disable" if locked else "")).tooltip("Remove step")
            with ui.row().classes("w-full items-center no-wrap gap-1 pl-5"):
                ui.button(self._step_time_text(p, op), icon="schedule",
                          on_click=lambda: self.step_time_dialog(p, op)).props(
                    "flat dense no-caps size=sm align=left").classes("flex-1 min-w-0 text-xs").tooltip(
                    "Processing time of this product on the machines of this type - click to edit")
                if has_amounts or op.scrap_rate:
                    ui.number("scrap %", value=round(op.scrap_rate * 100, 4) or None, step=0.5,
                              on_change=lambda e, op=op: self._set_scrap(e, op)
                              ).props("dense outlined").classes("w-20").tooltip(
                        "Share of the part's amounts lost as scrap at this step")
                if not locked:
                    n = len(op.goto)
                    ui.button(f"rework ({n})" if n else "rework", icon="alt_route",
                              on_click=lambda: self.rework_dialog(p, i)).props(
                        "flat dense no-caps size=sm" + ("" if n else " color=grey")).tooltip(
                        "Send a share of the parts back (rework) or ahead after this step"
                        + (f": {goto_to_text(op.goto)}" if n else ""))

    def _set_scrap(self, e, op: Operation) -> None:
        v = float(e.value or 0)
        err = None if 0 <= v < 100 else "must be 0 - 99.9 %"
        mark(e.sender, err)
        if not err:
            self.apply(lambda: setattr(op, "scrap_rate", v / 100))

    def _step_time_text(self, p: Product, op: Operation) -> str:
        ms = [m for m in self.sc.machines if m.type == op.machine_type]
        if not ms:
            return f"no {op.machine_type} machine on the floor"
        txt = sorted({dist_text(m.time_for(p.id), rate=m.rate_attr) for m in ms if m.default_time or
                      p.id in m.process_time} or {"no time"})
        own = sum(p.id in m.process_time for m in ms)
        return " | ".join(txt) + (f"  ({own} of {len(ms)} own)" if own and own < len(ms) else "")

    def step_time_dialog(self, p: Product, op: Operation) -> None:
        """The time of product `p` at this step, on every machine of the type - the same data as the
        machine panel (its default for all products, or an own time for this product)."""
        ms = [m for m in self.sc.machines if m.type == op.machine_type]
        with ui.dialog() as dlg, ui.card().classes("w-[460px] max-w-[95vw] gap-1"):
            ui.label(f"{p.id} on {op.machine_type}").classes("text-lg font-bold")
            if not ms:
                ui.label("No machine of this type on the floor yet (Layout ▸ Machines).").classes("text-sm")

            @ui.refreshable
            def body() -> None:
                for m in ms:
                    with ui.card().classes("w-full p-2 gap-1 shadow-none border"):
                        rate = bool(m.rate_attr)
                        if p.id in m.process_time:
                            with ui.row().classes("w-full items-center no-wrap"):
                                ui.label(f"{m.id}: own time for {p.id}").classes("font-semibold text-sm flex-1")
                                ui.button("use the machine default", on_click=lambda m=m: (
                                    m.process_time.pop(p.id, None), self.dirty(), body.refresh())).props(
                                    "flat dense no-caps size=sm")
                            dist_editor(f"{'Rate' if rate else 'Time'} of {p.id} on {m.id}", m.process_time[p.id],
                                        self.dirty, time=not rate)
                        else:
                            if m.default_time is None:
                                m.default_time = Dist(kind="const", a=5.0)
                            with ui.row().classes("w-full items-center no-wrap"):
                                ui.label(f"{m.id}: machine default (all products)").classes(
                                    "font-semibold text-sm flex-1")
                                ui.button(f"own time for {p.id}", on_click=lambda m=m: (
                                    m.process_time.__setitem__(p.id, m.default_time.model_copy()), self.dirty(),
                                    body.refresh())).props("flat dense no-caps size=sm")
                            dist_editor(f"{'Rate' if rate else 'Time'} on {m.id} (all products)", m.default_time,
                                        self.dirty, time=not rate)
            body()
            ui.label("Setup times, breakdowns and maintenance: Layout ▸ select the machine.").classes(
                "text-xs text-gray-500")
            with ui.row().classes("w-full justify-end"):
                ui.button("Done", on_click=dlg.close).props("flat no-caps")
        dlg.on("hide", lambda: (self.product_list.refresh(), self.props_panel.refresh()))
        dlg.open()

    def rework_dialog(self, p: Product, i: int) -> None:
        """Rework / branch targets of step i as rows (target step, share %) instead of '1=0.05; 4=20%'."""
        op = p.routing[i]
        rows = [{"to": k, "pct": round(v * 100, 4)} for k, v in sorted(op.goto.items())]
        n = len(p.routing)
        targets = {k: f"step {k} ({p.routing[k - 1].machine_type})" + (" - back" if k <= i + 1 else " - ahead")
                   for k in range(1, n + 1) if k != i + 2}
        with ui.dialog() as dlg, ui.card().classes("w-[460px] max-w-[95vw] gap-1"):
            ui.label(f"{p.id} after step {i + 1} ({op.machine_type})").classes("text-lg font-bold")
            ui.label("A share of the parts goes to another step instead of the next one: back = rework, ahead = "
                     "skip. The rest goes on to the next step.").classes("text-xs text-gray-500")

            @ui.refreshable
            def body() -> None:
                for r in rows:
                    with ui.row().classes("w-full items-center no-wrap gap-1"):
                        ui.select(targets, value=r["to"], label="goes to",
                                  on_change=lambda e, r=r: r.__setitem__("to", e.value)
                                  ).props("dense outlined options-dense").classes("flex-1")
                        ui.number("share %", value=r["pct"], min=0, max=100, step=1,
                                  on_change=lambda e, r=r: r.__setitem__("pct", float(e.value or 0))
                                  ).props("dense outlined").classes("w-24")
                        ui.button(icon="close", on_click=lambda r=r: (rows.remove(r), body.refresh())).props(
                            "flat dense round size=sm")
                rest = 100 - sum(r["pct"] for r in rows)
                ui.label(f"{max(rest, 0):g} % go on to the next step" if rest >= 0 else
                         "The shares add up to more than 100 %").classes(
                    "text-xs " + ("text-gray-600" if rest >= 0 else "text-red-700"))
            body()

            def add() -> None:
                free = [k for k in targets if k not in {r["to"] for r in rows}]
                if free:
                    rows.append({"to": free[0], "pct": 5.0})
                    body.refresh()

            def save() -> None:
                goto = {int(r["to"]): r["pct"] / 100 for r in rows if r["to"] and r["pct"] > 0}
                if len(goto) < len([r for r in rows if r["pct"] > 0]):
                    ui.notify("Each target step only once.", type="warning")
                    return
                if self.apply(lambda: setattr(op, "goto", goto), self.product_list):
                    dlg.close()

            with ui.row().classes("w-full items-center"):
                ui.button("Add target", icon="add", on_click=add).props("flat dense no-caps")
                ui.space()
                ui.button("Cancel", on_click=dlg.close).props("flat no-caps")
                ui.button("Apply", icon="check", on_click=save).props("no-caps color=primary")
        dlg.open()

    def duplicate_product(self, pid: str) -> None:
        box = {}
        if self.apply(lambda: box.__setitem__("id", duplicate_product(self.sc, pid)), self.process_tab,
                      redraw=True):
            ui.notify(f"{box['id']} added as a copy of {pid} (routing, times, arrivals) - rename it with ✎.",
                      type="positive")

    def _move_step(self, p: Product, i: int, d: int) -> None:
        j = i + d
        if not (0 <= j < len(p.routing)) or (p.assembled and min(i, j) == 0):
            return
        self.apply(lambda: p.routing.insert(j, p.routing.pop(i)), self.product_list)

    def _free_name(self, base: str) -> str:
        n = 1
        while any(p.id == f"{base}-{n}" for p in self.sc.products):
            n += 1
        return f"{base}-{n}"

    def _source_xy(self) -> tuple[float, float]:
        a = self.sc.arrivals[0] if self.sc.arrivals else None
        return (a.source_x, a.source_y) if a else (1.0, self.sc.layout.height / 2)

    def add_product(self, pid: str, mtype: str | None, iat) -> None:
        pid = (pid or "").strip()
        if not pid or any(p.id == pid for p in self.sc.products):
            ui.notify("Give the new product a unique name.", type="warning")
            return
        x, y = self._source_xy()
        color = PART_COLORS[len(self.sc.products) % len(PART_COLORS)]

        def change():
            self.sc.products.append(Product(id=pid, color=color,
                                            routing=[Operation(machine_type=mtype)] if mtype else []))
            self.sc.arrivals.append(Arrival(product=pid, interarrival=Dist(kind="exp", a=float(iat or 10)),
                                            source_x=x, source_y=y))
        if self.apply(change, self.process_tab, redraw=True):
            ui.notify(f"{pid} added with arrivals every {float(iat or 10):g} min - add its next steps.", type="positive")

    # ------------------------------------------------------------ assembly (BOM)
    def _comp_candidates(self, p: Product) -> list[str]:
        above, cur = {p.id}, p  # p and everything it ends up in (adding those would make a cycle)
        while (cur := self.sc.parent_of(cur.id)) is not None:
            above.add(cur.id)
        return [q.id for q in self.sc.products
                if q.id not in above and q.id not in p.components and self.sc.parent_of(q.id) is None]

    @ui.refreshable_method
    def bom_list(self) -> None:
        sc = self.sc
        types = [t.id for t in sc.machine_types]
        made = [p for p in sc.products if p.assembled]
        if not made:
            ui.label("No assemblies yet.").classes("text-xs text-gray-400")
        for p in made:
            with ui.card().classes("w-full p-2 gap-1 shadow-none border"):
                ui.label(f"{p.id} = " + " + ".join(f"{q} × {c}" for c, q in p.components.items())
                         + (f"  → {p.output_qty} parts" if p.output_qty > 1 else "")).classes("font-bold text-sm")
                ui.select(types, value=p.routing[0].machine_type, label="Assembled on (machine type)",
                          on_change=lambda e, p=p: self.apply(lambda: setattr(p.routing[0], "machine_type", e.value),
                                                              self.process_tab)
                          ).props("dense outlined").classes("w-full")
                for c in list(p.components):
                    with ui.row().classes("w-full items-center no-wrap gap-1"):
                        src = self.product(c)
                        how = ("purchased" if not src.routing else
                               " → ".join(o.machine_type for o in src.routing[(1 if src.assembled else 0):]) or "assembled")
                        ui.label(c).classes("w-20 text-sm font-semibold truncate")
                        ui.label(how).classes("text-xs text-gray-500 flex-1 truncate")
                        ui.number("qty", value=p.components[c], min=1, step=1, precision=0,
                                  on_change=lambda e, p=p, c=c: e.value and self.apply(
                                      lambda: p.components.__setitem__(c, int(e.value)))
                                  ).props("dense outlined").classes("w-20")
                        ui.button(icon="close", on_click=lambda p=p, c=c: self.apply(
                            lambda: p.components.pop(c), self.process_tab) if len(p.components) > 1 else ui.notify(
                                "An assembly needs at least one component - delete the assembly instead.")
                                  ).props("flat dense round size=sm").tooltip("Remove component")
                cands = self._comp_candidates(p)
                if cands:
                    ui.select(cands, label="+ add component", on_change=lambda e, p=p: e.value and self.apply(
                        lambda: p.components.__setitem__(e.value, 1), self.process_tab)
                              ).props("dense outlined").classes("w-full")
                with ui.row().classes("w-full no-wrap gap-1"):
                    ui.number("Output per kit", value=p.output_qty, min=1, step=1, precision=0,
                              on_change=lambda e, p=p: e.value and self.apply(
                                  lambda: setattr(p, "output_qty", int(e.value)))).props(
                        "dense outlined" + (" disable" if p.output_per else "")).classes("flex-1")
                    if sc.attr_names(p.id) or p.output_per:
                        ui.input("or split by amount", value=p.output_per or "", placeholder="m/5").props(
                            "dense outlined clearable").classes("flex-1").on(
                            "blur", lambda e, p=p: self._cal_text(p, "output_per", e.sender.value,
                                                                  lambda v: (v or "").strip() or None,
                                                                  self.process_tab)).tooltip(
                            "attribute/amount: one part per that amount of the kit, the last one takes the rest "
                            "(e.g. m/5: 17.5 m -> 4 parts). Empty = Output per kit")
                    ui.number("Kit buffer [kits]", value=p.kit_buffer, min=1, step=1, precision=0,
                              on_change=lambda e, p=p: self.apply(
                                  lambda: setattr(p, "kit_buffer", int(e.value) if e.value else None))
                              ).props("dense outlined clearable").classes("flex-1").tooltip(
                        "Waiting room per component in kits; empty = unlimited. A full lane blocks the feeder.")
                ui.button("Delete assembly", icon="delete", on_click=lambda p=p: self.apply(
                    lambda: delete_product(sc, p.id), self.process_tab)).props("flat color=negative dense no-caps")
        with ui.expansion("New assembly", icon="add").classes("w-full"):
            free = [q.id for q in sc.products if sc.parent_of(q.id) is None]
            name = ui.input("Product made", value=self._free_name("ASSY")).props("dense outlined").classes("w-full")
            mtype = ui.select(types, value=types[-1] if types else None, label="Assembled on (machine type)"
                              ).props("dense outlined").classes("w-full")
            comps = ui.select(free, multiple=True, label="Components (qty 1 each, edit after)"
                              ).props("dense outlined use-chips").classes("w-full")
            ui.button("Create", icon="merge_type", on_click=lambda: self.add_assembly(
                name.value, mtype.value, list(comps.value or []))).props("dense no-caps")
        with ui.expansion("New purchased part", icon="shopping_cart").classes("w-full"):
            ui.label("A part with no processing that arrives and goes straight to its assembly "
                     "(screws, cartons ...).").classes("text-xs text-gray-500")
            pname = ui.input("Part name", value=self._free_name("PART")).props("dense outlined").classes("w-full")
            iat = ui.number("Arrives every [min] (exponential mean)", value=10, min=0.1).props("dense outlined"
                                                                                                ).classes("w-full")
            ui.button("Create", icon="add", on_click=lambda: self.add_purchased(pname.value, iat.value)).props(
                "dense no-caps")

    def add_assembly(self, pid: str, mtype: str | None, comps: list[str]) -> None:
        pid = (pid or "").strip()
        if not pid or any(p.id == pid for p in self.sc.products):
            ui.notify("Give the new product a unique name.", type="warning")
            return
        if not mtype or not comps:
            ui.notify("Pick the assembly machine type and at least one component.", type="warning")
            return
        color = PART_COLORS[len(self.sc.products) % len(PART_COLORS)]
        if self.apply(lambda: self.sc.products.append(Product(
                id=pid, color=color, routing=[Operation(machine_type=mtype)], components={c: 1 for c in comps})),
                self.process_tab):
            ui.notify(f"{pid} is now assembled on {mtype}. Set quantities, then run.", type="positive")

    def add_purchased(self, pid: str, iat) -> None:
        pid = (pid or "").strip()
        if not pid or any(p.id == pid for p in self.sc.products):
            ui.notify("Give the part a unique name.", type="warning")
            return
        x, y = self._source_xy()
        arr = Arrival(product=pid, interarrival=Dist(kind="exp", a=float(iat or 10)), source_x=x, source_y=y)
        color = PART_COLORS[len(self.sc.products) % len(PART_COLORS)]
        if self.apply(lambda: (self.sc.products.append(Product(id=pid, color=color)), self.sc.arrivals.append(arr)),
                      self.process_tab):
            ui.notify(f"{pid} added - now add it as a component of an assembly.", type="positive")

    # ------------------------------------------------------------ machine types
    @ui.refreshable_method
    def type_list(self) -> None:
        sc = self.sc
        for t in sc.machine_types:
            n_m, n_s = type_usage(sc, t.id)
            with ui.card().classes("w-full p-2 gap-1 shadow-none border"):
                with ui.row().classes("w-full items-center no-wrap gap-2"):
                    color_button(t.color, lambda c, t=t: (setattr(t, "color", c), self.redraw()), "Machine colour")
                    ui.label(t.id).classes("font-bold text-sm")
                    ui.label(f"{n_m} machine(s) · {n_s} routing step(s)").classes("text-xs text-gray-500 flex-1")
                    ui.button(icon="edit", on_click=lambda t=t: self.rename_dialog("type", t.id)).props(
                        "flat dense round size=sm").tooltip("Rename")
                    ui.button(icon="delete", on_click=lambda t=t: self._delete_type(t.id)).props(
                        "flat dense round size=sm color=negative" + ("" if n_m == n_s == 0 else " disable")).tooltip(
                        "Delete (only when no machine or routing uses it)")
                with ui.row().classes("w-full no-wrap gap-1"):
                    num("Width [m]", t, "w", self.redraw, min=0.3, step=0.1)
                    num("Depth [m]", t, "h", self.redraw, min=0.3, step=0.1)
                    num("Height [m]", t, "height", self.redraw, min=0.3, step=0.1).tooltip("Only for the 3D view")
                    num("Cost / h", t, "cost_hour", self.dirty, min=0).tooltip(
                        "Cost per machine of this type and available hour (Results ▸ Cost)")
        with ui.row().classes("w-full items-center no-wrap gap-1"):
            new = ui.input("New type id", placeholder="e.g. DRILL").props("dense outlined").classes("flex-1")
            ui.button("Add type", icon="add", on_click=lambda: self.add_type(new.value)).props("dense no-caps")

    def add_type(self, tid: str) -> None:
        tid = (tid or "").strip()
        if not tid or any(t.id == tid for t in self.sc.machine_types) or any(ch in tid for ch in ":;,* "):
            ui.notify("Give the type a unique id without spaces or : ; , *", type="warning")
            return
        color = TYPE_COLORS[len(self.sc.machine_types) % len(TYPE_COLORS)]
        if self.apply(lambda: self.sc.machine_types.append(MachineType(id=tid, color=color)), self.process_tab):
            self.place_type = tid
            self.refresh_toolbar()
            self.layout_tab.refresh()
            ui.notify(f"Type {tid} added - place machines with the M tool, then use it in a routing.", type="positive")

    def _delete_type(self, tid: str) -> None:
        if self.apply(lambda: setattr(self.sc, "machine_types", [t for t in self.sc.machine_types if t.id != tid]),
                      self.process_tab):
            self.refresh_toolbar()
            self.layout_tab.refresh()

    # ------------------------------------------------------------ arrivals
    @ui.refreshable_method
    def arrival_list(self) -> None:
        sc = self.sc
        plain = [p.id for p in sc.products if not p.assembled]
        if not sc.arrivals:
            ui.label("No arrivals: nothing enters the system.").classes("text-xs text-red-600")
        for a in sc.arrivals:
            with ui.card().classes("w-full p-2 gap-1 shadow-none border"):
                with ui.row().classes("w-full items-center no-wrap gap-1"):
                    ui.select(plain, value=a.product, label="Product", on_change=lambda e, a=a: self.apply(
                        lambda: setattr(a, "product", e.value), self.process_tab, redraw=True)
                              ).props("dense outlined").classes("flex-1")
                    ui.button(icon="content_copy", on_click=lambda a=a: self.apply(
                        lambda: sc.arrivals.insert(sc.arrivals.index(a) + 1, a.model_copy(deep=True)),
                        self.process_tab, redraw=True)).props("flat dense round").tooltip("Duplicate this stream")
                    ui.button(icon="delete", on_click=lambda a=a: self.apply(
                        lambda: sc.arrivals.remove(a), self.process_tab, redraw=True)).props(
                        "flat dense round color=negative").tooltip("Delete this stream")
                rate = ui.label(_rate_text(a)).classes("text-xs text-gray-500")
                dist_editor("Time between arrivals", a.interarrival,
                            lambda a=a, rate=rate: (self.dirty(), rate.set_text(_rate_text(a))))
                with ui.row().classes("w-full no-wrap gap-1"):
                    ui.number("Quantity (empty = no limit)", value=a.quantity, step=1, precision=0,
                              on_change=lambda e, a=a: self._set_quantity(e, a)
                              ).props("dense outlined clearable").classes("flex-1")
                    num("IN x [m]", a, "source_x", self.redraw, step=0.5).classes(replace="w-24")
                    num("IN y [m]", a, "source_y", self.redraw, step=0.5).classes(replace="w-24")
                ui.input("Order id", value=a.order or "").props("dense outlined").classes("w-full").on(
                    "blur", lambda e, a=a: self._set_order(a, e.sender.value)).tooltip(
                    "Make this stream (a line of) an order: streams with the same id form one order. "
                    "Needs a quantity; const 0 between arrivals releases all parts at once")
                with ui.row().classes("w-full no-wrap gap-1"):
                    time_field("Release after", a, "start", self.dirty, point=True).tooltip(
                        "When the stream starts, counted from the run start")
                    time_field("Due after", a, "due", self.dirty, optional=True, point=True).tooltip(
                        "Due time of the order (all its parts done), from the run start: Results ▸ Orders")
        with ui.row().classes("w-full items-center no-wrap gap-1"):
            pick = ui.select(plain, value=plain[0] if plain else None, label="Product").props("dense outlined"
                                                                                               ).classes("flex-1")
            ui.button("Add stream", icon="add", on_click=lambda: self.add_arrival(pick.value)).props("dense no-caps")

    def _set_quantity(self, e, a: Arrival) -> None:
        q = int(e.value) if e.value is not None else None
        err = "must be ≥ 1" if q is not None and q < 1 else schema_error(Arrival, {**a.model_dump(), "quantity": q})
        mark(e.sender, err)
        if not err:
            a.quantity = q
            self.dirty()

    def _set_order(self, a: Arrival, text: str) -> None:
        oid = (text or "").strip() or None
        if oid == a.order:
            return

        def change():
            a.order = oid
            if oid and a.quantity is None:
                a.quantity = 10
            if not oid:
                a.due = None
        self.apply(change, self.arrival_list)

    def add_arrival(self, pid: str | None) -> None:
        if not pid:
            return
        x, y = self._source_xy()
        self.apply(lambda: self.sc.arrivals.append(Arrival(product=pid, interarrival=Dist(kind="exp", a=10.0),
                                                           source_x=x, source_y=y)), self.process_tab, redraw=True)

    # ------------------------------------------------------------ workers
    @ui.refreshable_method
    def worker_list(self) -> None:
        sc = self.sc
        if not sc.workers:
            ui.label("No worker pools: operations run without workers.").classes("text-xs text-gray-400")
        for w in sc.workers:
            used = sum(op.skill == w.skill for p in sc.products for op in p.routing)
            with ui.card().classes("w-full p-2 gap-1 shadow-none border"):
                with ui.row().classes("w-full items-center no-wrap gap-2"):
                    ui.icon("engineering").classes("text-indigo-700")
                    ui.label(w.id).classes("font-bold text-sm")
                    ui.label(f"skill {w.skill} · {used} routing step(s)").classes("text-xs text-gray-500 flex-1")
                    ui.button(icon="badge", on_click=lambda w=w: self.rename_dialog("skill", w.skill)).props(
                        "flat dense round size=sm").tooltip("Rename the skill everywhere")
                    ui.button(icon="delete", on_click=lambda w=w: self.apply(
                        lambda: sc.workers.remove(w), self.process_tab, redraw=True)).props(
                        "flat dense round size=sm color=negative").tooltip("Delete pool")
                with ui.row().classes("w-full no-wrap gap-1"):
                    num("Count", w, "count", self.dirty, cast=int, min=1, step=1)
                    num("Speed [m/min]", w, "speed", self.dirty, min=1)
                    num("Home x", w, "home_x", self.redraw, step=0.5)
                    num("Home y", w, "home_y", self.redraw, step=0.5)
                    num("Cost / h", w, "cost_hour", self.dirty, min=0).tooltip("Per person and available hour")
                self.calendar_select(w)
                ui.input("Extra skills / licences", value=", ".join(w.skills), placeholder="e.g. forklift, pallet_truck"
                         ).props("dense outlined").classes("w-full").on(
                    "blur", lambda e, w=w: self._set_skills(w, e.sender.value)).tooltip(
                    "Comma separated. Also lets them drive vehicles whose pool names this driver skill")
        with ui.row().classes("w-full items-center no-wrap gap-1"):
            wid = ui.input("Pool id", value=f"W{len(sc.workers) + 1}").props("dense outlined").classes("w-20")
            skill = ui.input("Skill", placeholder="e.g. setter").props("dense outlined").classes("flex-1")
            ui.button("Add pool", icon="person_add", on_click=lambda: self.add_worker(wid.value, skill.value)
                      ).props("dense no-caps")
        ui.label("Steps that need a skill wait for a free worker of that skill, who walks to the machine.").classes(
            "text-xs text-gray-500")

    # ------------------------------------------------------------ calendars
    def calendar_select(self, obj) -> None:
        """Calendar picker for a worker pool, mover pool or machine (none = always available)."""
        opts = {"": "always available", **{c.id: f"calendar {c.id}" for c in self.sc.calendars}}
        ui.select(opts, value=obj.calendar or "", label="Working time",
                  on_change=lambda e: self.apply(lambda: setattr(obj, "calendar", e.value or None))
                  ).props("dense outlined options-dense").classes("w-full").tooltip(
            "Shifts and breaks (Process › Shifts & breaks). Off time starts after the task in hand")

    @ui.refreshable_method
    def calendar_list(self) -> None:
        sc = self.sc
        if not sc.calendars:
            ui.label("No calendars: people, vehicles and machines are available all the time.").classes(
                "text-xs text-gray-400")
        for c in sc.calendars:
            users = [o.id for o in (*sc.workers, *sc.movers, *sc.machines) if o.calendar == c.id]
            with ui.card().classes("w-full p-2 gap-1 shadow-none border"):
                with ui.row().classes("w-full items-center no-wrap gap-2"):
                    ui.icon("schedule").classes("text-indigo-700")
                    ui.label(c.id).classes("font-bold text-sm")
                    hours = c.available(7 * 1440) / 60
                    ui.label(f"{hours:.0f} h/week · used by {', '.join(users) or 'nobody'}").classes(
                        "text-xs text-gray-500 flex-1 truncate")
                    ui.button(icon="delete", on_click=lambda c=c: self.delete_calendar(c)).props(
                        "flat dense round size=sm color=negative").tooltip("Delete calendar")
                self._interval_rows(c, "shifts")
                self._interval_rows(c, "breaks")
                with ui.row().classes("w-full no-wrap gap-1 items-center"):
                    num("Working days / week", c, "days", lambda: self.apply(lambda: None, self.calendar_list),
                        cast=int, min=1, max=7, step=1).tooltip("Monday on; time 0 is Monday 00:00")
                    ui.switch("Staggered breaks", value=c.stagger, on_change=lambda e, c=c: self.apply(
                        lambda: setattr(c, "stagger", bool(e.value)))).classes("whitespace-nowrap").tooltip(
                        "The k-th member of a pool takes each break k x its length later")
        with ui.row().classes("w-full items-center no-wrap gap-1"):
            cid = ui.input("Calendar id", value=f"C{len(sc.calendars) + 1}").props("dense outlined").classes("flex-1")
            ui.button("Add 3 x 8 h", icon="add", on_click=lambda: self.add_calendar(cid.value)).props("dense no-caps")
        ui.label("Off time (break, end of shift) starts once the task in hand is finished; a break then lasts its "
                 "full length.").classes("text-xs text-gray-500")

    def _interval_rows(self, c: Calendar, attr: str) -> None:
        """Shifts (start - end) or breaks (start, minutes) as rows with clock fields instead of the
        text '06:00-14:00; 14:00-22:00' / '10:00/15'. An end at or before the start runs into the next day."""
        shifts = attr == "shifts"
        ui.label("Shifts (none = all day)" if shifts else "Breaks (every day, inside working time)").classes(
            "text-xs text-gray-600 mt-1")
        items = list(getattr(c, attr))

        def commit(k: int, start: str | None = None, second=None) -> None:
            a, b = items[k]
            if shifts:
                a, b = a % 1440, b % 1440
            a = _clock(start) if start is not None else a
            if second is not None:
                b = _clock(second) if shifts else (float(second) if second not in ("", None) else None)
            if a is None or b is None:
                return
            if shifts and b <= a:
                b += 1440  # night shift
            if (a, b) != tuple(items[k]):
                new = [*items[:k], (float(a), float(b)), *items[k + 1:]]
                self.apply(lambda: setattr(c, attr, new), self.calendar_list)

        for k, (a, b) in enumerate(items):
            with ui.row().classes("w-full items-center no-wrap gap-1"):
                ui.input("from", value=hhmm(a)).props("dense outlined type=time").classes("flex-1").on(
                    "blur", lambda e, k=k: commit(k, start=e.sender.value))
                if shifts:
                    ui.input("to", value=hhmm(b)).props("dense outlined type=time").classes("flex-1").on(
                        "blur", lambda e, k=k: commit(k, second=e.sender.value))
                else:
                    ui.number("minutes", value=b, step=5).props("dense outlined").classes("flex-1").on(
                        "blur", lambda e, k=k: commit(k, second=e.sender.value))
                ui.button(icon="close", on_click=lambda k=k: self.apply(
                    lambda: setattr(c, attr, [x for j, x in enumerate(items) if j != k]), self.calendar_list)
                          ).props("flat dense round size=sm")

        def add() -> None:
            last = items[-1] if items else None
            nxt = ((last[1] % 1440, last[1] % 1440 + 480) if shifts else (last[0] + 120, 15.0)) if last else (
                (360.0, 840.0) if shifts else (600.0, 15.0))
            self.apply(lambda: setattr(c, attr, [*items, nxt]), self.calendar_list)
        ui.button("Add shift" if shifts else "Add break", icon="add", on_click=add).props("flat dense no-caps size=sm")

    def _cal_text(self, c, attr: str, text: str, parse, refresh=None, example: str = "") -> None:
        """Commit a text field (product amounts, scrap ...) parsed by `parse`; say why it could not be read
        and how it should look."""
        try:
            val = parse(text)
        except ValueError as ex:
            ui.notify(f"Could not read '{text}': {ex}" + (f". Write it like: {example}" if example else ""),
                      type="warning", multi_line=True)
            return
        if val != getattr(c, attr):
            self.apply(lambda: setattr(c, attr, val), refresh or self.calendar_list)

    def add_calendar(self, cid: str) -> None:
        cid = (cid or "").strip()
        if not cid or any(c.id == cid for c in self.sc.calendars):
            ui.notify("Give the calendar a unique id.", type="warning")
            return
        cal = Calendar(id=cid, shifts=[(360.0, 840.0), (840.0, 1320.0), (1320.0, 1800.0)],
                       breaks=[(600.0, 15.0), (720.0, 30.0), (1080.0, 15.0), (1200.0, 30.0), (60.0, 15.0), (180.0, 30.0)])
        self.apply(lambda: self.sc.calendars.append(cal), self.process_tab)

    def delete_calendar(self, c: Calendar) -> None:
        def change():
            self.sc.calendars.remove(c)
            for o in (*self.sc.workers, *self.sc.movers, *self.sc.machines):
                if o.calendar == c.id:
                    o.calendar = None
        self.apply(change, self.process_tab)

    def _set_skills(self, w, text: str) -> None:
        extra = [x.strip() for x in (text or "").split(",") if x.strip() and x.strip() != w.skill]
        if extra != w.skills:
            self.apply(lambda: setattr(w, "skills", list(dict.fromkeys(extra))), self.logistics_tab)

    def add_worker(self, wid: str, skill: str) -> None:
        wid, skill = (wid or "").strip(), (skill or "").strip()
        if not wid or not skill or any(w.id == wid for w in self.sc.workers):
            ui.notify("Give the pool a unique id and a skill.", type="warning")
            return
        L = self.sc.layout
        self.apply(lambda: self.sc.workers.append(WorkerPool(id=wid, skill=skill, home_x=L.width / 2, home_y=1.0)),
                   self.process_tab, redraw=True)


def _css(key) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in str(key))


def _rate_text(a: Arrival) -> str:
    mean = a.interarrival.mean()
    return (f"≈ {60 / mean:.1f} parts/h" if mean > 0 else "all at once") + (
        f", {a.quantity} parts in all" if a.quantity else "")


def _clock(v) -> float | None:
    """'06:30' (a time field's value) -> 390 minutes; None when empty or not a time."""
    try:
        h, m = str(v).split(":")[:2]
        return int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return None
