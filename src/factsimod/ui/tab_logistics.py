"""Logistics tab: WIP areas, conveyors, material handling (movers + transport rules)."""
from __future__ import annotations

import math

from nicegui import ui

from factsimod.layout.geometry import front
from factsimod.layout.paths import PathService
from factsimod.scenario.edit import free_id
from factsimod.scenario.models import (
    MOVER_OPERATOR,
    MOVER_SELF,
    Conveyor,
    Dist,
    Machine,
    MoverPool,
    Supply,
    TransportRule,
    WipArea,
)
from factsimod.ui.panels import dist_editor, num, swatch

AREA_COLORS = ["#7cb342", "#26a69a", "#ab47bc", "#ef6c00", "#5c6bc0"]


class LogisticsTab:
    @ui.refreshable_method
    def logistics_tab(self) -> None:
        L = self.sc.layout
        with self.exp("areas", "WIP areas", "inventory_2", default=True, caption=f"{len(L.wip_areas)}"):
            ui.label("Floor zones where parts wait before the machines they feed. When an area is full the "
                     "machine upstream is blocked.").classes("text-xs text-gray-500")
            self.area_list()
            with ui.row().classes("gap-1"):
                ui.button("Draw (A)", icon="highlight_alt", on_click=lambda: self.set_tool("area")).props("dense no-caps")
                ui.button("Add", icon="add", on_click=lambda: self.add_area(L.width / 2 - 1.5, L.height / 2 - 1, 3.0, 2.0)
                          ).props("dense flat no-caps")
        with self.exp("conveyors", "Conveyors", "linear_scale", caption=f"{len(L.conveyors)}"):
            ui.label("Parts moving from Start to End ride the belt instead of being carried. Click a belt to edit "
                     "it.").classes("text-xs text-gray-500")
            self.conveyor_list()
            with ui.row().classes("gap-1"):
                ui.button("Draw (B)", icon="gesture", on_click=lambda: self.set_tool("belt")).props("dense no-caps")
                ui.button("Add straight", icon="add", on_click=lambda: self.add_conveyor(*self._belt_guess())
                          ).props("dense flat no-caps")
        with self.exp("transport", "Material handling", "local_shipping",
                      caption=f"{len(self.sc.movers)} mover pools · {len(self.sc.transport)} rules"):
            ui.label("Parts are collected beside a machine (transfer batch) and moved by the machine's operator, a "
                     "handler or a forklift. Legs without a rule: each part moves on its own.").classes(
                "text-xs text-gray-500")
            self.transport_list()
        with self.exp("supplies", "Supplies", "inventory", caption=f"{len(self.sc.supplies)}"):
            ui.label("Consumables a machine uses up. When its stock + what is on order falls to the reorder point, "
                     "a delivery goes from the depot to the machine - carried by the transport rule whose From is "
                     "the item (else it moves on its own). A job waits while the stock is short.").classes(
                "text-xs text-gray-500")
            self.supply_list()

    # ------------------------------------------------------------ supplies
    @ui.refreshable_method
    def supply_list(self) -> None:
        sc = self.sc
        names = list(dict.fromkeys(k for p in sc.products for k in p.attrs))
        for su in sc.supplies:
            with ui.card().classes("w-full p-2 gap-1 shadow-none border"):
                with ui.row().classes("w-full items-center no-wrap gap-1"):
                    ui.label(f"{su.item} → {su.machine}").classes("font-bold text-sm flex-1")
                    if not sc.transport_rule(su.item, next(m.type for m in sc.machines if m.id == su.machine)):
                        ui.button("Rule", icon="local_shipping", on_click=lambda su=su: self.add_rule(su.item)).props(
                            "flat dense no-caps size=sm").tooltip("Add a transport rule for its deliveries")
                    ui.button(icon="delete", on_click=lambda su=su: self.apply(
                        lambda: sc.supplies.remove(su), self.logistics_tab, redraw=True)).props(
                        "flat dense round size=sm color=negative").tooltip("Delete supply")
                with ui.row().classes("w-full no-wrap gap-1"):
                    num("Use", su, "use_per", self.dirty, min=0, step=0.01).tooltip("Amount used per part / per unit")
                    ui.select({"": "per part", **{a: f"per {a}" for a in names}}, value=su.use_attr or "",
                              on_change=lambda e, su=su: self.apply(lambda: setattr(su, "use_attr", e.value or None))
                              ).props("dense outlined options-dense").classes("w-24")
                    num("Delivery", su, "unit_qty", self.dirty, min=0.001, step=1).tooltip("Amount one delivery brings")
                with ui.row().classes("w-full no-wrap gap-1"):
                    num("Reorder at", su, "reorder_point", self.dirty, min=0, step=1).tooltip(
                        "Order when stock + on order is this or less")
                    num("Depot x", su, "source_x", self.redraw, step=0.5)
                    num("Depot y", su, "source_y", self.redraw, step=0.5)
        mids = [m.id for m in sc.machines]
        with ui.expansion("New supply", icon="add").classes("w-full"):
            with ui.row().classes("w-full no-wrap gap-1"):
                item = ui.input("Item", value="SUPPLY").props("dense outlined").classes("flex-1")
                mach = ui.select(mids, value=mids[0] if mids else None, label="Machine").props(
                    "dense outlined").classes("flex-1")
            ui.button("Create", icon="add", on_click=lambda: self.add_supply(item.value, mach.value)).props(
                "dense no-caps")

    def add_supply(self, item: str, mid: str | None) -> None:
        item = (item or "").strip()
        if not item or not mid:
            ui.notify("Give the item a name and pick the machine.", type="warning")
            return
        m = next(m for m in self.sc.machines if m.id == mid)
        L = self.sc.layout
        x, y = min(max(m.x, 0.5), L.width - 0.5), min(L.height - 0.5, m.y + 4)
        su = Supply(item=item, machine=mid, unit_qty=10, reorder_point=2, source_x=x, source_y=y)
        if self.apply(lambda: self.sc.supplies.append(su), self.logistics_tab, redraw=True):
            ui.notify(f"{item} for {mid}: set the use and the depot, and a transport rule from {item}.", type="positive")

    # ------------------------------------------------------------ WIP areas
    @ui.refreshable_method
    def area_list(self) -> None:
        areas = self.sc.layout.wip_areas
        if not areas:
            ui.label("No WIP areas yet.").classes("text-xs text-gray-400")
        for a in areas:
            with ui.row().classes("w-full items-center no-wrap gap-2 cursor-pointer hover:bg-slate-100 rounded px-1"
                                  ).on("click", lambda a=a: self.select([("area", a.id)])):
                swatch(a.color, 10)
                ui.label(a.id).classes("font-semibold text-sm")
                ui.label(f"cap {a.size()} → {', '.join(a.machines) or 'no machine'}").classes(
                    "text-xs text-gray-500 flex-1 truncate")
                ui.icon("chevron_right").classes("text-gray-400")

    def add_area(self, x: float, y: float, w: float, h: float, feeds: list[str] | None = None) -> None:
        L = self.sc.layout
        aid = free_id("WIP", [a.id for a in L.wip_areas])
        if feeds is None:  # the machine whose access point is nearest (within 6 m) is the one it feeds
            ps = PathService(self.sc)
            cx, cy = x + w / 2, y + h / 2
            near = sorted((math.dist((cx, cy), ps.access_point(m.id)), m.id) for m in self.sc.machines)
            used = {mid for ar in L.wip_areas for mid in ar.machines}
            feeds = [mid for d, mid in near[:1] if d <= 6 and mid not in used]
        a = WipArea(id=aid, x=x, y=y, w=w, h=h, machines=feeds,
                    color=AREA_COLORS[len(L.wip_areas) % len(AREA_COLORS)])
        if self.apply(lambda: L.wip_areas.append(a), self.logistics_tab, redraw=True):
            self.select([("area", aid)])
            ui.notify(f"Added {aid}" + (f" feeding {feeds[0]}" if feeds else " - pick the machines it feeds"),
                      timeout=1800)

    def add_area_for(self, m: Machine) -> None:
        """A 3 × 2 m area in front of the machine (beyond its access point), feeding it."""
        t = self.sc.machine_type(m.type)
        fx, fy = front(m)
        w, h = (3.0, 2.0) if abs(fy) > 0.5 else (2.0, 3.0)
        dist = t.h / 2 + 1.5 + (h if abs(fy) > 0.5 else w) / 2
        cx, cy = m.x + fx * dist, m.y + fy * dist
        L = self.sc.layout
        x = self.snap(min(max(cx - w / 2, 0), L.width - w))
        y = self.snap(min(max(cy - h / 2, 0), L.height - h))
        used = {mid for ar in L.wip_areas for mid in ar.machines}
        self.add_area(x, y, w, h, feeds=[] if m.id in used else [m.id])

    # ------------------------------------------------------------ conveyors
    @ui.refreshable_method
    def conveyor_list(self) -> None:
        convs = self.sc.layout.conveyors
        if not convs:
            ui.label("No conveyors yet.").classes("text-xs text-gray-400")
        for c in convs:
            with ui.row().classes("w-full items-center no-wrap gap-2 cursor-pointer hover:bg-slate-100 rounded px-1"
                                  ).on("click", lambda c=c: self.select([("conveyor", c.id)])):
                swatch("#3a3f47", 10)
                ui.label(c.id).classes("font-semibold text-sm")
                ui.label(f"{c.start} → {c.end} · {c.speed:g} m/min" + (f" · cap {c.capacity}" if c.capacity else "")
                         ).classes("text-xs text-gray-500 flex-1 truncate")
                ui.icon("chevron_right").classes("text-gray-400")

    def _belt_guess(self) -> tuple[str, str, list]:
        """Start / end for a new straight belt: from the selected machine to its next step."""
        sel = next((self.obj_of(r) for r in self.sel if r[0] == "machine"), None)
        start, end = "SOURCE", "SINK"
        if sel is None and self.sc.products and self.sc.products[0].routing:
            first = self.sc.products[0].routing[0].machine_type
            end = next((m.id for m in self.sc.machines if m.type == first), "SINK")
        if sel is not None:
            start = sel.id
            for p in self.sc.products:
                ts = [o.machine_type for o in p.routing]
                if sel.type in ts and ts.index(sel.type) + 1 < len(ts):
                    nxt = ts[ts.index(sel.type) + 1]
                    end = next(m.id for m in self.sc.machines if m.type == nxt)
                    break
        return start, end, []

    def add_conveyor(self, start: str, end: str, points: list) -> None:
        convs = self.sc.layout.conveyors
        cid = free_id("BELT", [c.id for c in convs])
        c = Conveyor(id=cid, start=start, end=end, points=points)
        if self.apply(lambda: convs.append(c), self.logistics_tab, redraw=True):
            self.select([("conveyor", cid)])
            ui.notify(f"Added {cid}: {start} → {end}", timeout=1500)

    # ------------------------------------------------------------ material handling
    @ui.refreshable_method
    def transport_list(self) -> None:
        sc = self.sc
        focus = getattr(self, "focus", None)
        ui.label("Movers").classes("font-bold text-sm")
        if not sc.movers:
            ui.label("No handlers or forklifts yet.").classes("text-xs text-gray-400")
        for mp in sc.movers:
            ring = " ring-2 ring-amber-400" if focus == ("mover", mp.id) else ""
            with ui.column().classes(f"w-full gap-1 border-b pb-1 fsm-mover-{_css(mp.id)}{ring}"):
                with ui.row().classes("w-full items-center no-wrap gap-1"):
                    ui.label(mp.id).classes("w-14 text-sm font-semibold truncate")
                    ui.select({"handler": "handler", "forklift": "forklift", "pallet_truck": "pallet truck"},
                              value=mp.kind, on_change=lambda e, mp=mp: self.apply(
                        lambda: setattr(mp, "kind", e.value), redraw=True)).props("dense outlined").classes("flex-1")
                    ui.button(icon="edit", on_click=lambda mp=mp: self.rename_dialog("mover", mp.id)
                              ).props("flat dense round size=sm").tooltip("Rename")
                    ui.button(icon="close", on_click=lambda mp=mp: self.delete_mover(mp)
                              ).props("flat dense round size=sm").tooltip("Delete pool")
                with ui.row().classes("w-full no-wrap gap-1"):
                    ui.number("Count", value=mp.count, min=1, step=1, precision=0,
                              on_change=lambda e, mp=mp: e.value and self.apply(
                                  lambda: setattr(mp, "count", int(e.value)))).props("dense outlined").classes("flex-1")
                    ui.number("Speed [m/min]", value=mp.speed, min=1,
                              on_change=lambda e, mp=mp: e.value and self.apply(
                                  lambda: setattr(mp, "speed", float(e.value)))).props("dense outlined").classes("flex-1")
                    ui.number("Parts / trip", value=mp.capacity, min=1, step=1, precision=0,
                              on_change=lambda e, mp=mp: self.apply(
                                  lambda: setattr(mp, "capacity", int(e.value) if e.value else None))
                              ).props("dense outlined clearable").classes("flex-1").tooltip("Empty = the whole batch")
                with ui.row().classes("w-full no-wrap gap-1"):
                    ui.number("Empty [m/min]", value=mp.speed_empty, min=1,
                              on_change=lambda e, mp=mp: self.apply(
                                  lambda: setattr(mp, "speed_empty", float(e.value) if e.value else None))
                              ).props("dense outlined clearable").classes("flex-1").tooltip(
                        "Speed without load; empty = same as loaded")
                    ui.number("Load+unload [min]", value=mp.handling, min=0,
                              on_change=lambda e, mp=mp: self.apply(lambda: setattr(mp, "handling", float(e.value or 0)))
                              ).props("dense outlined").classes("flex-1").tooltip(
                        "Per trip; a rule's own load+unload > 0 replaces it on that leg")
                    ui.number("Stack [min]", value=mp.stack_time, min=0,
                              on_change=lambda e, mp=mp: self.apply(lambda: setattr(mp, "stack_time", float(e.value or 0)))
                              ).props("dense outlined").classes("flex-1").tooltip(
                        "Extra minutes per pallet put on an upper level of a WIP area")
                with ui.row().classes("w-full no-wrap gap-1 items-center"):
                    ui.switch("Can stack", value=mp.can_stack, on_change=lambda e, mp=mp: self.apply(
                        lambda: setattr(mp, "can_stack", bool(e.value)))).tooltip(
                        "Off (pallet truck): pallets go only on empty floor places, never on top of another")
                    skills = sorted({s_ for w in sc.workers for s_ in w.all_skills})
                    ui.select({"": "drives itself", **{k: f"driver: {k}" for k in skills}}, value=mp.driver_skill or "",
                              label="Driver", on_change=lambda e, mp=mp: self.apply(
                                  lambda: setattr(mp, "driver_skill", e.value or None))
                              ).props("dense outlined options-dense").classes("flex-1").tooltip(
                        "The vehicle runs only with a free worker of this skill (a person can change vehicles)")
                self.calendar_select(mp)
                num("Cost / h", mp, "cost_hour", self.dirty, min=0).tooltip(
                    "Per vehicle / handler and available hour (Results ▸ Cost)")
                with ui.row().classes("w-full no-wrap gap-1 items-center"):
                    ui.label("Home").classes("text-xs text-gray-500")
                    for attr in ("home_x", "home_y"):
                        ui.number(attr[-1], value=getattr(mp, attr), step=0.5,
                                  on_change=lambda e, mp=mp, attr=attr: e.value is not None and (
                                      setattr(mp, attr, float(e.value)), self.redraw())
                                  ).props("dense outlined").classes("flex-1")
                    ui.label("(or drag the home spot)").classes("text-xs text-gray-400")
        with ui.row().classes("gap-1"):
            ui.button("Handler", icon="person_add", on_click=lambda: self.add_mover("handler")).props("dense flat no-caps")
            ui.button("Forklift", icon="forklift", on_click=lambda: self.add_mover("forklift")).props("dense flat no-caps")
            ui.button("Pallet truck", icon="pallet", on_click=lambda: self.add_mover("pallet_truck")).props(
                "dense flat no-caps")
        with ui.row().classes("w-full no-wrap gap-1 items-center mt-1"):
            ui.select({"fifo": "oldest task first", "nearest": "nearest task first"}, value=sc.run.dispatch,
                      label="Same priority", on_change=lambda e: self.apply(lambda: setattr(sc.run, "dispatch", e.value))
                      ).props("dense outlined options-dense").classes("flex-1").tooltip(
                "A free vehicle takes the highest-priority task it can serve; among equal priorities the oldest "
                "or the nearest one")
            ui.switch("Diagonal paths", value=sc.run.diagonal_moves, on_change=lambda e: self.apply(
                lambda: setattr(sc.run, "diagonal_moves", bool(e.value)), redraw=True)).tooltip(
                "Off = everyone moves only along x / y (aisles); distances become Manhattan-like")
        ui.label("Transport rules").classes("font-bold text-sm mt-2")
        if not sc.transport:
            ui.label("No rules: every part moves on its own at the part handling speed.").classes(
                "text-xs text-gray-400")
        starts = (["*", "SOURCE"] + [t.id for t in sc.machine_types] + [m.id for m in sc.machines]
                  + list(dict.fromkeys(su.item for su in sc.supplies)))
        ends = ["*"] + [t.id for t in sc.machine_types] + ["SINK"]
        names = [MOVER_SELF, MOVER_OPERATOR] + [mp.id for mp in sc.movers]
        for i, r in enumerate(sc.transport):
            ring = " ring-2 ring-amber-400" if focus == ("rule", i) else ""
            with ui.card().classes(f"w-full p-2 gap-1 shadow-none border fsm-rule-{i}{ring}"):
                with ui.row().classes("w-full no-wrap gap-1 items-center"):
                    ui.label(f"{i + 1}").classes("text-xs font-bold text-gray-500")
                    ui.select(starts, value=r.start, label="From (id / type)", on_change=lambda e, r=r: self.apply(
                        lambda: setattr(r, "start", e.value))).props("dense outlined").classes("flex-1")
                    ui.select(ends, value=r.end, label="To (type)", on_change=lambda e, r=r: self.apply(
                        lambda: setattr(r, "end", e.value))).props("dense outlined").classes("flex-1")
                    ui.button(icon="delete", on_click=lambda r=r: self.apply(
                        lambda: sc.transport.remove(r), self.logistics_tab)).props("flat dense round color=negative")
                with ui.row().classes("w-full no-wrap gap-1"):
                    ui.number("Batch [parts]", value=r.batch, min=1, step=1, precision=0,
                              on_change=lambda e, r=r: e.value and self.apply(lambda: setattr(r, "batch", int(e.value)))
                              ).props("dense outlined").classes("flex-1").tooltip("Parts collected before a move")
                    ui.number("Max wait [min]", value=r.max_wait, min=0.1,
                              on_change=lambda e, r=r: self.apply(
                                  lambda: setattr(r, "max_wait", float(e.value) if e.value else None))
                              ).props("dense outlined clearable").classes("flex-1").tooltip(
                        "Send a smaller batch after this time; empty = always wait for a full batch")
                    ui.number("Load+unload [min]", value=r.handling, min=0,
                              on_change=lambda e, r=r: self.apply(lambda: setattr(r, "handling", float(e.value or 0)))
                              ).props("dense outlined").classes("flex-1").tooltip("0 = the vehicle's own load+unload")
                with ui.row().classes("w-full no-wrap gap-1"):
                    ui.number("Priority", value=r.priority, step=1, precision=0,
                              on_change=lambda e, r=r: e.value is not None and self.apply(
                                  lambda: setattr(r, "priority", int(e.value)))).props("dense outlined").classes(
                        "flex-1").tooltip("Higher = served first by the vehicles; default 0")
                    ui.select({"share": "draw by share", "first_free": "first free vehicle"}, value=r.mode,
                              label="Choose mover", on_change=lambda e, r=r: self.apply(lambda: setattr(r, "mode", e.value)
                                                                                        )).props(
                        "dense outlined options-dense").classes("flex-1").tooltip(
                        "first free vehicle = any listed vehicle pool, whichever is free first (shares ignored)")
                ui.label("Who moves it (share %; 0 = never)").classes("text-xs text-gray-600")
                with ui.row().classes("w-full gap-1"):
                    for nm in names:
                        ui.number(nm.lower() if nm in (MOVER_SELF, MOVER_OPERATOR) else nm, value=r.movers.get(nm, 0),
                                  min=0, step=5, on_change=lambda e, r=r, nm=nm: self._set_share(r, nm, e.value)
                                  ).props("dense outlined").classes("w-20")
                timed = ui.switch("Measured trip time (instead of distance / speed)", value=r.time is not None,
                                  on_change=lambda e, r=r: self.apply(lambda: setattr(
                                      r, "time", Dist(kind="tri", a=2.0, b=3.0, c=5.0) if e.value else None),
                                      self.transport_list))
                if timed.value and r.time is not None:
                    dist_editor("Loaded trip time", r.time, self.dirty)
        ui.button("Add rule", icon="add", on_click=lambda: self.add_rule()).props("dense no-caps")

    def _set_share(self, r: TransportRule, name: str, v) -> None:
        def change():
            if v:
                r.movers[name] = float(v)
            else:
                r.movers.pop(name, None)
        self.apply(change)

    def add_mover(self, kind: str) -> None:
        base = {"forklift": "FL", "pallet_truck": "PT"}.get(kind, "H")
        n = 1
        while any(m.id == f"{base}{n}" for m in self.sc.movers):
            n += 1
        L = self.sc.layout
        mp = MoverPool(id=f"{base}{n}", kind=kind, speed={"forklift": 100.0, "pallet_truck": 70.0}.get(kind, 60.0),
                       can_stack=kind != "pallet_truck",
                       capacity=None, home_x=L.width / 2, home_y=1.0)
        if self.apply(lambda: self.sc.movers.append(mp), self.logistics_tab, redraw=True):
            ui.notify(f"Added {mp.id} - give it a share in a transport rule.", type="positive")

    def delete_mover(self, mp: MoverPool) -> None:
        def change():
            self.sc.movers.remove(mp)
            for r in self.sc.transport:
                r.movers.pop(mp.id, None)
                if not r.movers:
                    r.movers[MOVER_SELF] = 1.0
        self.apply(change, self.logistics_tab, redraw=True)

    def add_rule(self, start: str = "*") -> None:
        end = "*"
        m = next((x for x in self.sc.machines if x.id == start), None)
        if m is not None:  # suggest: from this machine to its next step
            for p in self.sc.products:
                ts = [o.machine_type for o in p.routing]
                if m.type in ts:
                    i = ts.index(m.type)
                    end = ts[i + 1] if i + 1 < len(ts) else "SINK"
                    break
        mv = {self.sc.movers[0].id: 1.0} if self.sc.movers else {MOVER_OPERATOR: 1.0}
        if self.apply(lambda: self.sc.transport.append(TransportRule(start=start, end=end, batch=10, movers=mv)),
                      self.logistics_tab):
            self.exp_open["transport"] = True
            self.logistics_tab.refresh()
            self.show_tab("Logistics")
            ui.notify(f"Rule {len(self.sc.transport)}: {start} → {end}, batch 10", timeout=1500)


def _css(key) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in str(key))
