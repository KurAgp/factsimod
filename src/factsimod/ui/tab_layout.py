"""Layout tab: properties of the selected object(s), floor size, machine list, walls, IN / OUT."""
from __future__ import annotations

from collections import Counter

from nicegui import ui

from factsimod.layout.paths import PathService, polyline_length
from factsimod.scenario.edit import free_id
from factsimod.scenario.models import (
    CampaignItem,
    Conveyor,
    Dist,
    Machine,
    Rect,
    WipArea,
    attrs_from_text,
    attrs_to_text,
)
from factsimod.ui.panels import dist_editor, num, swatch, time_field

ALIGN = [("left", "align_horizontal_left", "Align left edges"),
         ("hcenter", "align_horizontal_center", "Align centres (vertical line through the first selected)"),
         ("right", "align_horizontal_right", "Align right edges"),
         ("top", "align_vertical_top", "Align back edges (top in the plan)"),
         ("vcenter", "align_vertical_center", "Align centres (horizontal line through the first selected)"),
         ("bottom", "align_vertical_bottom", "Align front edges (bottom in the plan)")]


class LayoutTab:
    @ui.refreshable_method
    def layout_tab(self) -> None:
        self.getting_started()
        with ui.card().classes("w-full p-3 gap-1 shadow-none border border-slate-200"):
            self.props_panel()
        L = self.sc.layout
        with self.exp("floor", "Floor", "square_foot", caption=f"{L.width:g} × {L.height:g} m") as self.floor_exp:
            with ui.row().classes("w-full no-wrap gap-1"):
                num("Width x [m]", L, "width", self._floor_changed, min=5, max=1000, step=1)
                num("Depth y [m]", L, "height", self._floor_changed, min=5, max=1000, step=1)
            num("Path grid [m]", L, "cell", self._floor_changed, min=0.25, max=2, step=0.25).tooltip(
                "Resolution of the walking-path grid; also the snap step when dragging")
            ui.label("Objects keep their position; anything outside the floor is listed in the model check."
                     ).classes("text-xs text-gray-500")
            ui.button("Fit view to floor", icon="fit_screen", on_click=self.view.fit).props("flat dense no-caps")
        with self.exp("machines", "Machines", "precision_manufacturing", default=True,
                      caption=f"{len(self.sc.machines)} on the floor"):
            self.machine_list()
            with ui.row().classes("w-full items-center no-wrap gap-1 mt-1"):
                pick = ui.select([t.id for t in self.sc.machine_types], value=self.place_type, label="Type",
                                 on_change=lambda e: setattr(self, "place_type", e.value)
                                 ).props("dense outlined options-dense").classes("w-28")
                ui.button("Place by clicking", icon="ads_click", on_click=lambda: (
                    setattr(self, "place_type", pick.value), self.set_tool("machine"))).props("dense no-caps")
                ui.button(icon="add", on_click=lambda: self.add_machine(pick.value, self.sc.layout.width / 2,
                                                                         self.sc.layout.height / 2)
                          ).props("dense flat round").tooltip("Add in the middle of the floor")
        with self.exp("walls", "Walls & obstacles", "fence", caption=f"{len(L.obstacles)}"):
            self.obstacle_list()
        with self.exp("docks", "IN / OUT", "login"):
            self.dock_list()
        ui.label("Tips: drag objects to move them (snaps to the grid) · Shift+click selects several · right click "
                 "for a menu · T rotates · Del deletes · Ctrl+Z undoes.").classes("text-xs text-gray-400 px-1")

    # ------------------------------------------------------------ getting started
    def getting_started(self) -> None:
        """A checklist of the five steps to a first result for a new or incomplete model, until it has run
        once (or is hidden)."""
        sc = self.sc
        if getattr(self, "checklist_off", False) or self.replay is not None:
            return
        ready = sc.machine_types and sc.machines and any(p.routing for p in sc.products) and sc.arrivals
        if ready and self.path is not None:  # a saved, complete model: nothing to guide
            return
        steps = [("Machine types", bool(sc.machine_types), lambda: self._open_exp("types", "Process")),
                 ("Machines on the floor (M tool or Machines ▸ +)", bool(sc.machines), lambda: None),
                 ("A product with its routing and times", any(p.routing for p in sc.products),
                  lambda: self._open_exp("products", "Process")),
                 ("Arrivals (demand)", bool(sc.arrivals), lambda: self._open_exp("arrivals", "Process")),
                 ("Run the simulation (R)", False, self.start_run)]
        with ui.card().classes("w-full p-2 gap-0 shadow-none border border-amber-300 bg-amber-50"):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Getting started").classes("font-bold text-sm flex-1")
                ui.button(icon="close", on_click=self._hide_checklist).props("flat dense round size=sm").tooltip(
                    "Hide this list")
            for k, (text, done, go) in enumerate(steps, 1):
                with ui.row().classes("w-full items-center no-wrap gap-1 cursor-pointer").on("click", go):
                    ui.icon("check_circle" if done else "radio_button_unchecked", size="xs").classes(
                        "text-green-600" if done else "text-gray-400")
                    ui.label(f"{k}. {text}").classes("text-xs " + ("text-gray-500 line-through" if done else ""))

    def _hide_checklist(self) -> None:
        self.checklist_off = True
        self.layout_tab.refresh()

    def _open_exp(self, key: str, tab: str) -> None:
        self.exp_open[key] = True
        self.process_tab.refresh()
        self.show_tab(tab)

    # ------------------------------------------------------------ floor
    def _floor_changed(self) -> None:
        L = self.sc.layout
        self.floor_exp.props(f'caption="{L.width:g} × {L.height:g} m"')
        self.redraw()
        self.view.fit()

    # ------------------------------------------------------------ properties of the selection
    @ui.refreshable_method
    def props_panel(self) -> None:
        refs = self.sel
        if not refs:
            ui.label("Nothing selected").classes("text-gray-500 font-semibold")
            ui.label("Click an object in the view (Shift+click for several) or pick a tool above the view. "
                     "Properties appear here.").classes("text-xs text-gray-400")
            return
        if len(refs) > 1:
            self._multi_props(refs)
            return
        ref = refs[0]
        o = self.obj_of(ref)
        if o is None:
            ui.label("Nothing selected").classes("text-gray-500")
            return
        kind = ref[0]
        if kind == "machine":
            self._machine_props(o)
        elif kind == "area":
            self._area_props(o)
        elif kind == "obstacle":
            self._obstacle_props(ref[1], o)
        elif kind == "conveyor":
            self._conveyor_props(o)
        elif kind == "source":
            self._source_props(o)
        elif kind == "sink":
            self._sink_props()

    def _title(self, color: str | None, name: str, sub: str, rename=None, duplicate: bool = True,
               delete: bool = True) -> None:
        with ui.row().classes("w-full items-center no-wrap gap-2"):
            if color:
                swatch(color)
            ui.label(name).classes("font-bold text-base truncate")
            ui.label(sub).classes("text-xs text-gray-500 truncate")
            ui.space()
            if rename:
                ui.button(icon="edit", on_click=rename).props("flat dense round size=sm").tooltip("Rename")
            if duplicate:
                ui.button(icon="content_copy", on_click=self.duplicate_sel).props("flat dense round size=sm"
                                                                                   ).tooltip("Duplicate (Ctrl+D)")
            if delete:
                ui.button(icon="delete", on_click=self.delete_selected).props("flat dense round size=sm color=negative"
                                                                              ).tooltip("Delete (Del)")

    def _machine_moved(self, m: Machine) -> None:
        if self.sc.layout.conveyors:
            self.redraw()
        else:
            self.view.place_machine(m)
            self.view.select(self.sel_viz())
            self.layout_changed()

    def _machine_props(self, m: Machine) -> None:
        t = self.sc.machine_type(m.type)
        self._title(t.color, m.id, f"{m.type} · {t.w:g} × {t.h:g} m", rename=lambda: self.rename_dialog("machine", m.id))
        with ui.row().classes("w-full no-wrap gap-1 items-center"):
            num("x [m]", m, "x", lambda: self._machine_moved(m), step=0.5)
            num("y [m]", m, "y", lambda: self._machine_moved(m), step=0.5)
            ui.button(icon="rotate_left", on_click=lambda: self.rotate_selected(-90)).props("flat dense round"
                                                                                            ).tooltip("Turn left")
            ui.label(f"{m.rotation:g}°").classes("text-sm w-9 text-center").tooltip(
                "0° = front (access side, yellow stripe) faces down in the top view")
            ui.button(icon="rotate_right", on_click=lambda: self.rotate_selected(90)).props("flat dense round"
                                                                                            ).tooltip("Turn right (T)")
        ui.select([x.id for x in self.sc.machine_types], value=m.type, label="Machine type",
                  on_change=lambda e: e.value != m.type and self.apply(lambda: setattr(m, "type", e.value),
                                                                       self.props_panel, self.machine_list, redraw=True)
                  ).props("dense outlined").classes("w-full")
        ui.switch("Generator (fills parts itself, takes no input)", value=m.generator,
                  on_change=lambda e: self._set_generator(m, e.value)).tooltip(
            "Makes step 1 of its products without waiting for input, one part after the other; blocked when its "
            "output places are full")
        if m.generator:
            self._generator_props(m)
        else:
            with ui.row().classes("w-full no-wrap gap-1 items-center"):
                num("Parallel jobs", m, "capacity", self.dirty, cast=int, min=1, step=1).tooltip(
                    "How many parts it processes at the same time")
                ui.switch("Input buffer", value=m.queue_capacity is not None,
                          on_change=lambda e: self._toggle(m, "queue_capacity", e.value, 3)).classes("whitespace-nowrap")
                if m.queue_capacity is not None:
                    num("Slots", m, "queue_capacity", self.dirty, cast=int, min=1, step=1)
            area = self.sc.area_for(m.id)
            ui.label(f"WIP area: {area.id} (cap {area.size()})" if area else "WIP area: none (parts wait at the machine)"
                     ).classes("text-xs text-gray-600")
        if m.default_time is None:
            m.default_time = Dist(kind="const", a=5.0)
        names = list(dict.fromkeys([k for p in self.sc.products for k in p.attrs] + ([m.rate_attr] if m.rate_attr else [])))
        if names:
            ui.select({"": "minutes per part", **{a: f"rate: {a} per minute" for a in names}}, value=m.rate_attr or "",
                      label="Time basis", on_change=lambda e: self.apply(lambda: setattr(m, "rate_attr", e.value or None),
                                                                         self.props_panel)
                      ).props("dense outlined").classes("w-full").tooltip(
                "Rate: minutes = the part's amount ÷ the rate (12 m at 4 m/min = 3 min)")
        rate = f"Rate [{m.rate_attr}/min]" if m.rate_attr else ""
        dist_editor(f"{rate or 'Fill time per part'} (all products)" if m.generator else
                    f"{rate or 'Processing time'} (all products)", m.default_time, self.dirty, time=not m.rate_attr)
        what = "Changeover time when the campaign switches product" if m.generator else "Setup time when the product changes"
        ui.switch(what, value=m.setup_time is not None,
                  on_change=lambda e: self._toggle(m, "setup_time", e.value, Dist(kind="uniform", a=1.0, b=3.0)))
        if m.setup_time is not None:
            dist_editor("Changeover time" if m.generator else "Setup time", m.setup_time, self.dirty)
        prods = [p for p in self.sc.products if any(op.machine_type == m.type for op in p.routing)]
        if prods:
            with ui.expansion(f"Per-product times ({len(m.process_time)} of {len(prods)} products)", icon="tune",
                              value=bool(m.process_time)).classes("w-full border rounded"):
                ui.label("A product without its own time uses the processing time above.").classes(
                    "text-xs text-gray-500")
                for p in prods:
                    with ui.row().classes("w-full items-center no-wrap gap-2"):
                        swatch(p.color, 10)
                        ui.switch(f"{p.id}: own {'rate' if m.rate_attr else 'time'}", value=p.id in m.process_time,
                                  on_change=lambda e, p=p: self._toggle_pt(m, p.id, e.value))
                    if p.id in m.process_time:
                        dist_editor(f"{p.id} on {m.id}", m.process_time[p.id], self.dirty, time=not m.rate_attr)
        if names or m.scrap_bin or m.setup_scrap:
            self._scrap_props(m, names)
        self.calendar_select(m)
        ui.switch("Breakdowns", value=bool(m.mtbf and m.mttr), on_change=lambda e: self._toggle_breakdowns(m, e.value))
        if m.mtbf and m.mttr:
            dist_editor("Time between failures (MTBF)", m.mtbf, self.dirty)
            dist_editor("Repair time (MTTR)", m.mttr, self.dirty)
            if not m.generator:
                ui.switch("A failure interrupts the running job", value=m.preempt, on_change=lambda e: (
                    setattr(m, "preempt", bool(e.value)), self.dirty())).tooltip(
                    "On: the job stops at once and goes on after the repair. Off: the job is finished first")
        ui.switch("Planned maintenance", value=m.pm_every is not None, on_change=lambda e: self._toggle_pm(m, e.value))
        if m.pm_every is not None:
            with ui.row().classes("w-full no-wrap gap-1"):
                time_field("Every", m, "pm_every", self.dirty, lo=1).tooltip(
                    "Clock time between two maintenances; the running job is finished first")
                time_field("Takes", m, "pm_time", self.dirty, lo=0.1)
        with ui.row().classes("gap-1 mt-1"):
            ui.button("WIP area", icon="inventory_2", on_click=lambda: self.add_area_for(m)).props(
                "flat dense no-caps").tooltip("Add a WIP area in front, feeding this machine")
            ui.button("Conveyor", icon="linear_scale", on_click=lambda: self.start_belt_from(("machine", m.id))
                      ).props("flat dense no-caps").tooltip("Draw a belt starting here")
            ui.button("Transport rule", icon="local_shipping", on_click=lambda: self.add_rule(start=m.id)
                      ).props("flat dense no-caps").tooltip("Collect and move parts leaving this machine")

    def _gen_products(self, m: Machine) -> list[str]:
        return [p.id for p in self.sc.products if not p.assembled and p.routing and p.routing[0].machine_type == m.type]

    def _set_generator(self, m: Machine, on: bool) -> None:
        m.generator = on
        prods = self._gen_products(m)
        if on and not m.campaign and len(prods) > 1:  # several products start here: plan them a day each
            m.campaign = [CampaignItem(product=p, duration=1440.0) for p in prods]
        self.redraw()
        self.dirty()
        self.props_panel.refresh()

    def _generator_props(self, m: Machine) -> None:
        """Output places, start offset and campaign (product plan) of a generator machine."""
        with ui.row().classes("w-full no-wrap gap-1 items-center"):
            ui.switch("Output places", value=m.output_slots is not None,
                      on_change=lambda e: (self._toggle(m, "output_slots", e.value, 2), self.redraw())
                      ).classes("whitespace-nowrap").tooltip("Pallet places at its output, the one being filled "
                                                             "included; off = unlimited (never blocked)")
            if m.output_slots is not None:
                num("Places", m, "output_slots", lambda: (self.dirty(), self.redraw()), cast=int, min=1, step=1)
            num("Start offset [min]", m, "start_offset", self.dirty, min=0, step=60).tooltip(
                "The campaign plan starts this much later (its first item runs longer), so lines do not all "
                "change product at the same time")
        prods = self._gen_products(m)
        if not prods:
            ui.label(f"No product starts its routing on type {m.type} - nothing to make.").classes(
                "text-xs text-red-600")
            return
        with ui.expansion(f"Campaign ({len(m.campaign) or 'none'})", icon="event_repeat",
                          value=bool(m.campaign) or len(prods) > 1).classes("w-full border rounded"):
            ui.label("Products in this order, repeating. Duration = hours on the plan (the changeover is part of it), "
                     "count = parts; 'from then on' only as the last item. Empty = its only product."
                     ).classes("text-xs text-gray-500")
            for i, it in enumerate(m.campaign):
                self._campaign_row(m, i, it, prods)
            ui.button("Add item", icon="add", on_click=lambda: self._campaign_add(m, prods)).props("flat dense no-caps")

    def _campaign_row(self, m: Machine, i: int, it: CampaignItem, prods: list[str]) -> None:
        kinds = {"duration": "hours", "count": "parts", "forever": "from then on"}
        kind = "duration" if it.duration is not None else "count" if it.count is not None else "forever"

        def set_prod(e):
            it.product = e.value
            self.dirty()

        def set_kind(e):
            it.duration = 24 * 60.0 if e.value == "duration" else None
            it.count = 10 if e.value == "count" else None
            self.dirty()
            self.props_panel.refresh()

        def set_val(e):
            if e.value is None:
                return
            if it.duration is not None:
                it.duration = max(1.0, float(e.value) * 60)
            else:
                it.count = max(1, int(e.value))
            self.dirty()

        with ui.row().classes("w-full no-wrap gap-1 items-center"):
            ui.label(f"{i + 1}").classes("text-xs text-gray-500 w-3")
            ui.select(prods, value=it.product if it.product in prods else None, on_change=set_prod
                      ).props("dense outlined options-dense").classes("w-20")
            ui.select(kinds, value=kind, on_change=set_kind).props("dense outlined options-dense").classes("w-28")
            if kind != "forever":
                ui.number(value=round(it.duration / 60, 2) if it.duration is not None else it.count, min=0,
                          on_change=set_val).props("dense outlined").classes("flex-1 min-w-0")
            ui.button(icon="delete", on_click=lambda: (m.campaign.pop(i), self.dirty(), self.props_panel.refresh())
                      ).props("flat dense round size=sm color=negative")

    def _campaign_add(self, m: Machine, prods: list[str]) -> None:
        if m.campaign and m.campaign[-1].duration is None and m.campaign[-1].count is None:
            m.campaign[-1].duration = 1440.0  # the old last item ran for ever: give it a day
        used = [it.product for it in m.campaign]
        nxt = next((p for p in prods if p not in used), prods[0])
        m.campaign.append(CampaignItem(product=nxt, duration=1440.0))
        self.dirty()
        self.props_panel.refresh()

    def _scrap_props(self, m: Machine, names: list[str]) -> None:
        """Scrap per setup and the scrap bin (full bins leave as parts of a product, e.g. to a scrap processing station)."""
        ui.input("Scrap at each setup / changeover", value=attrs_to_text(m.setup_scrap), placeholder="e.g. kg=2"
                 ).props("dense outlined").classes("w-full").on(
            "blur", lambda e: self._cal_text(m, "setup_scrap", e.sender.value, attrs_from_text, self.props_panel,
                                             "kg=2")
        ).tooltip("Amounts lost each time the machine changes product (scrap of the steps: Process ▸ scrap %)")
        ui.switch("Scrap bin", value=m.scrap_bin is not None, on_change=lambda e: self._toggle_bin(m, e.value, names)
                  ).tooltip("Scrap of this machine fills a bin; a full bin leaves as a part of the chosen product "
                            "(its routing, e.g. a scrap processing station, and where it leaves) and is carried like any part")
        if m.scrap_bin is None:
            return
        with ui.row().classes("w-full no-wrap gap-1"):
            ui.input("Full at", value=m.scrap_bin, placeholder="kg/50").props("dense outlined").classes("flex-1").on(
                "blur", lambda e: self._cal_text(m, "scrap_bin", e.sender.value, lambda v: (v or "").strip() or None,
                                                 self.props_panel)).tooltip("attribute/amount, e.g. kg/50")
            ui.select([p.id for p in self.sc.products if not p.assembled], value=m.scrap_product,
                      label="Full bin becomes", on_change=lambda e: self.apply(
                          lambda: setattr(m, "scrap_product", e.value), self.props_panel)
                      ).props("dense outlined options-dense").classes("flex-1")

    def _toggle_bin(self, m: Machine, on: bool, names: list[str]) -> None:
        if not on:
            self.apply(lambda: (setattr(m, "scrap_bin", None), setattr(m, "scrap_product", None)), self.props_panel)
            return
        cands = [p.id for p in self.sc.products if not p.assembled and not p.attrs
                 and not any(a.product == p.id for a in self.sc.arrivals)]
        if not cands:
            ui.notify("First add a product for full bins (Process ▸ New product, e.g. SCRAP with the scrap processing station as its "
                      "step, no arrivals), then switch the bin on.", type="warning", multi_line=True)
            self.props_panel.refresh()
            return
        used = [x.scrap_product for x in self.sc.machines if x.scrap_product in cands]
        self.apply(lambda: (setattr(m, "scrap_bin", f"{names[0] if names else 'kg'}/1"),
                            setattr(m, "scrap_product", used[0] if used else cands[0])), self.props_panel)

    def _toggle(self, obj, attr: str, on: bool, value) -> None:
        setattr(obj, attr, value if on else None)
        self.dirty()
        self.props_panel.refresh()

    def _toggle_pt(self, m: Machine, pid: str, on: bool) -> None:
        if on:
            base = m.default_time or Dist(kind="const", a=5.0)
            m.process_time[pid] = base.model_copy()
        else:
            m.process_time.pop(pid, None)
        self.dirty()
        self.props_panel.refresh()

    def _toggle_pm(self, m: Machine, on: bool) -> None:
        m.pm_every, m.pm_time = (480.0, 30.0) if on else (None, 0.0)
        self.dirty()
        self.props_panel.refresh()

    def _toggle_breakdowns(self, m: Machine, on: bool) -> None:
        m.mtbf, m.mttr = (Dist(kind="exp", a=120.0), Dist(kind="exp", a=10.0)) if on else (None, None)
        self.dirty()
        self.props_panel.refresh()

    def _area_props(self, a: WipArea) -> None:
        def changed():
            self.redraw()
            self.area_list.refresh()
            if info:
                info[0].text = summary()
                info[1].text = f"Capacity = places that fit ({a.room()})"

        def summary() -> str:
            lanes, deep = a.grid()
            return (f"{lanes} lanes x {deep} places x {a.levels} levels = {a.room()} pallets · "
                    f"{a.w * a.h:.1f} m², {a.w * a.h / max(a.size(), 1):.2f} m²/pallet")

        info: list = []
        self._title(a.color, a.id, "WIP area", rename=lambda: self.rename_dialog("area", a.id))
        with ui.row().classes("w-full no-wrap gap-1"):
            for attr, lab in (("x", "x [m]"), ("y", "y [m]"), ("w", "w [m]"), ("h", "h [m]")):
                num(lab, a, attr, changed, step=0.5, min=0 if attr in "xy" else 0.7)
        ui.select([m.id for m in self.sc.machines], value=list(a.machines), multiple=True, label="Feeds machines",
                  on_change=lambda e: (setattr(a, "machines", list(e.value or [])), changed())
                  ).props("dense outlined use-chips").classes("w-full")
        ui.label("Pallet places").classes("text-sm text-gray-600 mt-1")
        with ui.row().classes("w-full no-wrap gap-1"):
            num("Pallet x [m]", a, "slot_w", changed, step=0.05, min=0.1)
            num("Pallet y [m]", a, "slot_h", changed, step=0.05, min=0.1)
            num("Gap [m]", a, "gap", changed, step=0.05, min=0)
        with ui.row().classes("w-full no-wrap gap-1"):
            num("Levels", a, "levels", changed, cast=int, step=1, min=1)
            ui.select({"x": "along x", "y": "along y"}, value=a.lane_dir, label="Lanes",
                      on_change=lambda e: (setattr(a, "lane_dir", e.value), changed())
                      ).props("dense outlined").classes("w-full")
            ui.select({0.0: "low end", 180.0: "high end"}, value=float(a.rotation) % 360, label="Entry",
                      on_change=lambda e: (setattr(a, "rotation", float(e.value)), changed())
                      ).props("dense outlined").classes("w-full")
        with ui.row().classes("w-full no-wrap gap-1"):
            num("Aisle every n lanes", a, "aisle_every", changed, cast=int, step=1, min=0)
            num("Aisle width [m]", a, "aisle_w", changed, step=0.1, min=0)
        info.append(ui.label(summary()).classes("text-xs text-gray-500"))
        auto = ui.switch(f"Capacity = places that fit ({a.room()})",
                         value=a.capacity is None,
                         on_change=lambda e: (setattr(a, "capacity", None if e.value else a.size()), changed(),
                                              self.props_panel.refresh()))
        info.append(auto)
        if not auto.value:
            num("Capacity [parts]", a, "capacity", changed, cast=int, min=1, step=1)
        ui.color_input("Colour", value=a.color, on_change=lambda e: (setattr(a, "color", e.value), changed())
                       ).props("dense outlined").classes("w-full")
        ui.label("Dwell and picking").classes("text-sm text-gray-600 mt-1")
        with ui.row().classes("w-full no-wrap gap-1"):
            num("Min dwell [min]", a, "min_dwell", self.dirty, step=10, min=0).tooltip(
                "A part may leave only this long after it was made (finish at its previous station)")
            ui.select({"fifo": "FIFO", "oldest_ready": "oldest ready", "lane_fifo": "lane FIFO (flow)",
                       "lane_block": "lane block (one end)"}, value=a.pick_rule, label="Pick rule",
                      on_change=lambda e: (setattr(a, "pick_rule", e.value), changed())
                      ).props("dense outlined").classes("w-full")
        with ui.row().classes("w-full no-wrap gap-1"):
            ui.select({"none": "any", "product": "product", "origin": "origin station", "origin+product": "origin + product"},
                      value=a.lane_key, label="One lane holds",
                      on_change=lambda e: (setattr(a, "lane_key", e.value), changed())
                      ).props("dense outlined").classes("w-full")
            ui.number("Close lane after [min]", value=a.lane_close_after, min=1, step=10,
                      on_change=lambda e: (setattr(a, "lane_close_after", float(e.value) if e.value else None),
                                           self.dirty())
                      ).props("dense outlined clearable").classes("w-full").tooltip(
                "Lane block: close a lane that is not full this long after it opened (empty = only when full)")
        ui.label("Parts waiting for the listed machines park here; a full area blocks the machine upstream. "
                 "Top pallets always leave first."
                 ).classes("text-xs text-gray-500")

    def _obstacle_props(self, i: int, o: Rect) -> None:
        self._title("#7d8793", f"Wall {i + 1}", "obstacle - nobody walks through")
        with ui.row().classes("w-full no-wrap gap-1"):
            for attr in ("x", "y", "w", "h"):
                num(f"{attr} [m]", o, attr, self.redraw, step=0.5, min=0 if attr in "xy" else 0.2)

    def _conveyor_props(self, c: Conveyor) -> None:
        self._title("#3a3f47", c.id, f"{c.start} → {c.end}", duplicate=False)
        st = ["SOURCE"] + [m.id for m in self.sc.machines] + ["SINK"]
        with ui.row().classes("w-full no-wrap gap-1"):
            ui.select(st[:-1], value=c.start, label="Start", on_change=lambda e: self.apply(
                lambda: setattr(c, "start", e.value), redraw=True)).props("dense outlined").classes("flex-1")
            ui.select(st[1:], value=c.end, label="End", on_change=lambda e: self.apply(
                lambda: setattr(c, "end", e.value), redraw=True)).props("dense outlined").classes("flex-1")
        with ui.row().classes("w-full no-wrap gap-1"):
            num("Speed [m/min]", c, "speed", self.dirty, min=0.1)
            ui.number("Capacity (empty = ∞)", value=c.capacity, min=1, step=1,
                      on_change=lambda e: (setattr(c, "capacity", int(e.value) if e.value else None), self.dirty())
                      ).props("dense outlined clearable").classes("w-full")
        ui.input("Points  x,y; x,y; ...", value="; ".join(f"{x:g},{y:g}" for x, y in c.points),
                 on_change=lambda e: self._set_points(c, e.value)).props("dense outlined").classes("w-full")
        length = polyline_length(PathService(self.sc).conveyor_points(c))
        ui.label(f"Length {length:.1f} m · ride {length / c.speed:.1f} min. Points empty = straight belt between the "
                 "stations.").classes("text-xs text-gray-500")
        ui.button("Redraw by clicking", icon="gesture", on_click=lambda: self._reroute(c)).props("flat dense no-caps")

    def _reroute(self, c: Conveyor) -> None:
        start = c.start
        self.sc.layout.conveyors.remove(c)
        self.redraw()
        ref = ("machine", start) if start not in ("SOURCE", "SINK") else ("source", 0)
        self.select([], show=False)
        self.start_belt_from(ref)
        ui.notify(f"Click the bends, then {c.end} - the belt keeps the name of the new one.", timeout=2500)

    def _set_points(self, c: Conveyor, text: str) -> None:
        try:
            pts = [tuple(float(v) for v in p.split(",")) for p in text.split(";") if p.strip()]
            if any(len(p) != 2 for p in pts) or len(pts) == 1:
                raise ValueError
        except ValueError:
            return  # keep typing; apply once the text is a valid list
        c.points = pts
        self.redraw()

    def _source_props(self, a) -> None:
        group = [x for x in self.sc.arrivals if (x.source_x, x.source_y) == (a.source_x, a.source_y)]
        self._title("#2f80c4", "IN", "source - parts enter here", duplicate=False, delete=False)
        with ui.row().classes("w-full no-wrap gap-1"):
            for attr in ("source_x", "source_y"):
                ui.number(f"{attr[-1]} [m]", value=getattr(a, attr), step=0.5,
                          on_change=lambda e, attr=attr: e.value is not None and self._move_source(group, attr, e.value)
                          ).props("dense outlined").classes("w-full")
        ui.label("Arrivals here: " + ", ".join(f"{x.product} (every {x.interarrival.mean():.1f} min)" for x in group)
                 ).classes("text-xs text-gray-600")
        ui.button("Edit arrivals", icon="login", on_click=lambda: (self.exp_open.__setitem__("arrivals", True),
                                                                   self.process_tab.refresh(), self.show_tab("Process"))
                  ).props("flat dense no-caps")

    def _move_source(self, group, attr: str, v: float) -> None:
        for x in group:
            setattr(x, attr, float(v))
        self.redraw()

    def _sink_props(self) -> None:
        r = self.sc.run
        self._title("#3c4650", "OUT", "sink - finished parts leave here", duplicate=False, delete=False)
        with ui.row().classes("w-full no-wrap gap-1"):
            num("x [m]", r, "sink_x", self.redraw, step=0.5)
            num("y [m]", r, "sink_y", self.redraw, step=0.5)

    def _multi_props(self, refs) -> None:
        kinds = Counter(k for k, _ in refs)
        ui.label(f"{len(refs)} objects selected").classes("font-bold")
        ui.label(", ".join(f"{n} {k}{'s' if n > 1 else ''}" for k, n in kinds.items())).classes("text-xs text-gray-500")
        ui.label("Align").classes("text-xs text-gray-600 mt-1")
        with ui.row().classes("gap-0 items-center"):
            for mode, icon, tip in ALIGN:
                ui.button(icon=icon, on_click=lambda m=mode: self.align(m)).props("flat dense").tooltip(tip)
            ui.separator().props("vertical").classes("mx-1")
            ui.button(icon="horizontal_distribute", on_click=lambda: self.distribute("x")).props("flat dense"
                                                                                                ).tooltip("Equal gaps along x")
            ui.button(icon="vertical_distribute", on_click=lambda: self.distribute("y")).props("flat dense"
                                                                                              ).tooltip("Equal gaps along y")
        with ui.row().classes("gap-1"):
            if kinds.get("machine"):
                ui.button("Rotate", icon="rotate_right", on_click=lambda: self.rotate_selected(90)).props("flat dense no-caps")
            ui.button("Duplicate", icon="content_copy", on_click=self.duplicate_sel).props("flat dense no-caps")
            ui.button("Delete", icon="delete", on_click=self.delete_selected).props("flat dense no-caps color=negative")
        ui.label("Drag one of them to move all · arrow keys nudge (Shift = 2 m) · Shift+click removes one."
                 ).classes("text-xs text-gray-500")

    # ------------------------------------------------------------ lists
    @ui.refreshable_method
    def machine_list(self) -> None:
        sel = {k for kind, k in self.sel if kind == "machine"}
        if not self.sc.machines:
            ui.label("No machines yet.").classes("text-xs text-gray-400")
        for m in self.sc.machines:
            t = self.sc.machine_type(m.type)
            cls = "w-full items-center no-wrap gap-2 cursor-pointer rounded px-1 hover:bg-slate-100"
            with ui.row().classes(cls + (" bg-amber-100" if m.id in sel else "")).on(
                    "click", lambda e, m=m: self.select([("machine", m.id)], toggle=e.args.get("shiftKey", False))):
                swatch(t.color, 10)
                ui.label(m.id).classes("text-sm font-semibold w-20 truncate")
                ui.label(m.type).classes("text-xs text-gray-500 w-14 truncate")
                ui.label(f"({m.x:g}, {m.y:g})" + (f" · {m.rotation:g}°" if m.rotation else "")).classes(
                    "text-xs text-gray-500 flex-1 truncate")
                if m.generator:
                    ui.icon("factory", size="xs").classes("text-gray-500").tooltip("generator (makes parts itself)")
                if m.setup_time is not None:
                    ui.icon("published_with_changes", size="xs").classes("text-gray-400").tooltip("setup time")
                if m.mtbf:
                    ui.icon("build", size="xs").classes("text-gray-400").tooltip("breakdowns")

    @ui.refreshable_method
    def obstacle_list(self) -> None:
        obs = self.sc.layout.obstacles
        if not obs:
            ui.label("No walls yet.").classes("text-xs text-gray-400")
        for i, o in enumerate(obs):
            with ui.row().classes("w-full no-wrap gap-1 items-center"):
                ui.label(f"{i + 1}").classes("text-xs text-gray-500 w-4 cursor-pointer").on(
                    "click", lambda i=i: self.select([("obstacle", i)]))
                for attr in ("x", "y", "w", "h"):
                    num(attr, o, attr, self.redraw, step=0.5, min=0 if attr in "xy" else 0.2)
                ui.button(icon="delete", on_click=lambda i=i: (self.select([("obstacle", i)], show=False),
                                                               self.delete_selected())).props("flat dense color=negative")
        with ui.row().classes("gap-1"):
            ui.button("Draw (W)", icon="fence", on_click=lambda: self.set_tool("wall")).props("dense no-caps")
            ui.button("Add", icon="add", on_click=lambda: self.add_obstacle(
                self.sc.layout.width / 2, self.sc.layout.height / 2 - 2, 1.0, 4.0)).props("dense flat no-caps")

    @ui.refreshable_method
    def dock_list(self) -> None:
        seen: dict[tuple[float, float], list[int]] = {}
        for i, a in enumerate(self.sc.arrivals):
            seen.setdefault((a.source_x, a.source_y), []).append(i)
        for (x, y), idx in seen.items():
            prods = ", ".join(dict.fromkeys(self.sc.arrivals[i].product for i in idx))
            with ui.row().classes("w-full items-center no-wrap gap-2 cursor-pointer hover:bg-slate-100 rounded px-1").on(
                    "click", lambda i=idx[0]: self.select([("source", i)])):
                swatch("#2f80c4", 10)
                ui.label("IN").classes("text-sm font-semibold w-10")
                ui.label(f"({x:g}, {y:g}) · {prods}").classes("text-xs text-gray-500 flex-1 truncate")
        r = self.sc.run
        with ui.row().classes("w-full items-center no-wrap gap-2 cursor-pointer hover:bg-slate-100 rounded px-1").on(
                "click", lambda: self.select([("sink", "")])):
            swatch("#3c4650", 10)
            ui.label("OUT").classes("text-sm font-semibold w-10")
            ui.label(f"({r.sink_x:g}, {r.sink_y:g})").classes("text-xs text-gray-500 flex-1")
        ui.label("Drag the IN / OUT pads in the view to move them.").classes("text-xs text-gray-400")

    # ------------------------------------------------------------ create / rename
    def add_machine(self, tid: str | None, x: float, y: float, select: bool = True) -> None:
        if tid is None:
            ui.notify("Add a machine type first (Process ▸ Machine types).", type="warning")
            return
        base = next((m for m in self.sc.machines if m.type == tid), None)
        new = base.model_copy(deep=True) if base else Machine(id="", type=tid, x=0, y=0,
                                                              default_time=Dist(kind="const", a=5.0))
        new.id = free_id(tid, [m.id for m in self.sc.machines])
        new.x, new.y = x, y
        if self.apply(lambda: self.sc.machines.append(new)):
            self.view.add_machine(new)
            self.layout_changed()
            self.layout_tab.refresh()
            self.logistics_tab.refresh()
            if select:
                self.select([("machine", new.id)])
            else:
                self.view.select(self.sel_viz())
            ui.notify(f"Added {new.id} at ({x:g}, {y:g})", timeout=900)

    def add_obstacle(self, x: float, y: float, w: float, h: float) -> None:
        L = self.sc.layout
        if self.apply(lambda: L.obstacles.append(Rect(x=x, y=y, w=w, h=h)), self.layout_tab, redraw=True):
            self.select([("obstacle", len(L.obstacles) - 1)])

    def rename_dialog(self, kind: str, old: str) -> None:
        from factsimod.scenario import edit

        ops = {"machine": (edit.rename_machine, lambda: [m.id for m in self.sc.machines]),
               "area": (_rename_area, lambda: [a.id for a in self.sc.layout.wip_areas]),
               "product": (edit.rename_product, lambda: [p.id for p in self.sc.products]),
               "type": (edit.rename_type, lambda: [t.id for t in self.sc.machine_types]),
               "mover": (edit.rename_mover, lambda: [m.id for m in self.sc.movers]),
               "skill": (edit.rename_skill, list)}
        fn, taken = ops[kind]
        with ui.dialog() as dlg, ui.card().classes("w-[380px]"):
            ui.label(f"Rename {kind} {old}").classes("text-lg font-bold")
            ui.label("Every reference (areas, belts, routings, rules ...) is updated.").classes("text-xs text-gray-500")
            inp = ui.input("New name", value=old).props("autofocus dense outlined").classes("w-full")
            msg = ui.label("").classes("text-xs text-red-600")

            def ok():
                new = (inp.value or "").strip()
                if not new or new == old:
                    dlg.close()
                    return
                if new in taken() or any(ch in new for ch in ":;,"):
                    msg.text = "That name is taken or contains : ; ,"
                    return
                dlg.close()
                if self.apply(lambda: fn(self.sc, old, new), redraw=True):
                    self.sel = [(k, new if k == kind and key == old else key) for k, key in self.sel]
                    self.refresh_tabs()
                    self.view.select(self.sel_viz())
                    self.refresh_toolbar()

            inp.on("keydown.enter", ok)
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dlg.close).props("flat")
                ui.button("Rename", on_click=ok).props("color=primary")
        dlg.open()


def _rename_area(sc, old: str, new: str) -> None:
    for a in sc.layout.wip_areas:
        if a.id == old:
            a.id = new
    for p in sc.products:
        p.sink = new if p.sink == old else p.sink
