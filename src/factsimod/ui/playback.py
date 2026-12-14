"""Play bar under the 3D view: play / pause / rewind / speed / time slider / follow a part / live WIP chips."""
from __future__ import annotations

from nicegui import ui

from factsimod.ui.scene_view import MOVER_COLOR, QUEUE_COLOR, STATE_COLOR, WORKER_COLOR

SPEEDS = {"1x": 1, "2x": 2, "5x": 5, "10x": 10, "30x": 30, "60x": 60}  # sim-minutes per real second


class Playback:
    def build_transport(self) -> None:
        with ui.card().classes("w-full py-1 px-2 gap-1 shadow"):
            with ui.row().classes("items-center w-full no-wrap gap-2"):
                self.play_btn = ui.button(icon="play_arrow", on_click=self.toggle_play).props("round dense"
                                                                                               ).tooltip("Play / pause (Space)")
                ui.button(icon="replay", on_click=lambda: self.seek(0)).props("round dense flat").tooltip("Rewind (Home)")
                ui.select(list(SPEEDS), value="5x", on_change=lambda e: setattr(self, "speed", SPEEDS[e.value])
                          ).props("dense outlined options-dense").classes("w-[74px]").tooltip("Sim minutes per second")
                with ui.column().classes("flex-1 min-w-[80px] gap-0"):
                    self.slider = ui.slider(min=0, max=self.sc.run.horizon, step=0.5, value=0,
                                            on_change=self.on_scrub).classes("w-full")
                    self.shift_bar = ui.element("div").classes("w-full").style(
                        "position:relative;height:4px;margin:-6px 0 2px 0;padding:0 10px")
                self.clock = ui.label("t = 0.0 min").classes("w-40 font-mono text-xs whitespace-nowrap")
                self.follow_sel = ui.select(["Off"], value="Off", label="Follow part", with_input=True,
                                            on_change=self.on_follow).props("dense outlined options-dense"
                                                                            ).classes("w-28").tooltip(
                    "Camera follows a part (or click a part in the view)")
            with ui.row().classes("w-full items-center gap-2 text-xs no-wrap overflow-hidden"):
                self.wip_chips = ui.row().classes("gap-1 items-center no-wrap")
                self.queue_label = ui.label("Run the simulation (R), then Play (Space).").classes(
                    "text-gray-600 truncate flex-1")
                with ui.button(icon="palette").props("flat dense round size=sm color=grey-7") as lb:
                    with ui.menu().classes("p-2"):
                        self.legend()
                lb.tooltip("Legend")

    def legend(self) -> None:
        ui.label("Machine state (floor ring; no ring = idle; stack light: green busy, amber idle / blocked / away, red down)").classes("text-xs font-bold")
        with ui.row().classes("gap-3 text-xs"):
            for st in ("busy", "idle", "blocked", "down", "away", "changeover", "off"):
                ui.html(f'<span style="color:{STATE_COLOR[st]}">&#9632;</span> '
                        f'{"operator away" if st == "away" else "off (calendar)" if st == "off" else st}')
        ui.label("Objects").classes("text-xs font-bold mt-1")
        with ui.row().classes("gap-3 text-xs"):
            for color, name in ((QUEUE_COLOR, "queue tower"), (WORKER_COLOR, "worker"),
                                (MOVER_COLOR["handler"], "handler"), (MOVER_COLOR["forklift"], "forklift"),
                                (MOVER_COLOR["pallet_truck"], "pallet truck"),
                                ("#7cb342", "WIP area (bar = fill)"), ("#90a4ae", "part not ready yet (min dwell)"),
                                ("#455a64", "generator output places (light pallet = filling)"),
                                ("#b0bec5", "see-through person / vehicle = on break or off shift"),
                                ("#ffb74d", "time bar: breaks"), ("#90a4ae", "time bar: off shift"),
                                ("#3a3f47", "conveyor"),
                                ("#f2c12e", "access side (front)")):
                ui.html(f'<span style="color:{color}">&#9632;</span> {name}')

    # ------------------------------------------------------------ controls
    def toggle_play(self) -> None:
        if not self.replay:
            ui.notify("Run the simulation first (R).", type="warning")
            return
        if not self.playing and self.t >= self.replay.horizon:
            self.seek(0)
        self.playing = not self.playing
        self.play_btn.props(f"icon={'pause' if self.playing else 'play_arrow'}")

    def on_follow(self, e) -> None:
        self.follow_id = None if e.value in (None, "Off") else e.value
        if self.follow_id is None:
            self.view.set_view(self.view.view)
        else:
            self.render()

    def seek(self, t: float) -> None:
        self.t = t
        self.slider.value = t
        self.render()

    def on_scrub(self, e) -> None:
        if not self.playing:
            self.t = float(e.value)
            self.render()

    def tick(self) -> None:
        if not (self.playing and self.replay):
            return
        self.t = min(self.t + self.speed * 0.05, self.replay.horizon)
        self.slider.value = self.t
        self.render()
        if self.t >= self.replay.horizon:
            self.toggle_play()

    def shift_bands(self) -> None:
        """Breaks (amber) and off-shift time (grey) of the calendars in use, under the time slider."""
        sc = self.sc
        used = [c for c in sc.calendars if any(o.calendar == c.id for o in (*sc.machines, *sc.workers, *sc.movers))]
        key = (sc.run.horizon, tuple(c.model_dump_json() for c in used))
        if getattr(self, "_band_key", None) == key:
            return
        self._band_key = key
        self.shift_bar.clear()
        H = sc.run.horizon or 1.0
        n = max(1, len(used))
        with self.shift_bar:
            for row, c in enumerate(used[:3]):
                for a, b, why in c.off_intervals(H):
                    color = "#ffb74d" if why == "break" else "#90a4ae"
                    ui.element("div").style(
                        f"position:absolute;left:calc(10px + (100% - 20px) * {a / H:.5f});"
                        f"width:calc((100% - 20px) * {(b - a) / H:.5f});top:{row * 4 / min(n, 3):.1f}px;"
                        f"height:{4 / min(n, 3):.1f}px;background:{color}").tooltip(
                        f"{c.id}: {why} {a / 60:.1f}-{b / 60:.1f} h")

    def render(self) -> None:
        self.shift_bands()
        if not self.replay:
            return
        h, m = divmod(int(self.t), 60)
        self.clock.text = f"t = {self.t:6.1f} min ({h:d}:{m:02d})"
        q = self.view.render(self.replay, self.t)
        if self.follow_id:
            p = self.replay.position(self.follow_id, self.t)
            if p:
                self.view.follow(*p)
        w = self.replay.wip_breakdown(self.t)
        kits = self.replay.kit_status(self.t)
        gens = [m for m in self.sc.machines if m.generator]
        key = (tuple(a.id for a in self.sc.layout.wip_areas), tuple(sorted(self.replay.kit_machines)),
               tuple(m.id for m in gens), tuple(self.replay.amount_t))
        if getattr(self, "_chip_key", None) != key:  # (re)build the badges only when the areas change
            self._chip_key = key
            self.wip_chips.clear()
            with self.wip_chips:
                self._chips = {
                    "total": ui.badge("", color="indigo").tooltip("Parts in the system"),
                    "processing": ui.badge("", color="green"),
                    "queued": ui.badge("", color="orange").tooltip("Waiting for a machine (incl. WIP areas)"),
                    "to_move": ui.badge("", color="purple").tooltip("On transfer piles: waiting for the batch or a mover"),
                    "other": ui.badge("", color="grey").tooltip("Moving, blocked or waiting at the source"),
                }
                self._area_chips = {a: ui.badge("", color="teal") for a in key[0]}
                self._kit_chips = {m: ui.badge("", color="blue-grey").tooltip("Kit lanes: parts waiting / needed per kit")
                                   for m in key[1]}
                self._gen_chips = {m: ui.badge("", color="brown").tooltip(
                    "Generator: product it fills · pallets on its output places (incl. the one filling)") for m in key[2]}
                self._amount_chip = ui.badge("", color="blue-grey").tooltip(
                    "Amounts finished so far (and scrapped)") if key[3] else None
        for name, lab in (("total", "WIP"), ("processing", "in process"), ("queued", "waiting"),
                          ("to_move", "to move"), ("other", "moving/blocked")):
            self._chips[name].set_text(f"{lab} {w[name]}")
        for a in self.sc.layout.wip_areas:
            n, cap = self.replay.area_count(a.id, self.t), a.size()
            ready = f" · ready {self.replay.ready_count(a.id, self.t)}" if a.min_dwell > 0 else ""
            self._area_chips[a.id].set_text(f"{a.id} {n}/{cap}{ready}")
            self._area_chips[a.id].props(f"color={'red' if n >= cap else 'teal'}")
        for mid, chip in self._kit_chips.items():
            lanes = kits.get(mid, {})
            parts = []
            for c, n in sorted(lanes.items()):
                par = self.sc.parent_of(c)
                parts.append(f"{c} {n}/{par.components[c] if par else '?'}")
            ready = all(n >= (self.sc.parent_of(c).components[c] if self.sc.parent_of(c) else 1) for c, n in lanes.items())
            chip.set_text(f"{mid} kit: " + " · ".join(parts))
            chip.props(f"color={'green' if ready and lanes else 'blue-grey'}")
        for m in gens:
            st = self.replay.machine_state(m.id, self.t)
            n = self.replay.output_count(m.id, self.t)
            cap = f"/{m.output_slots}" if m.output_slots else ""
            self._gen_chips[m.id].set_text(f"{m.id} {self.replay.gen_product(m.id, self.t) or '-'} · out {n}{cap}")
            self._gen_chips[m.id].props(f"color={'red' if st == 'blocked' else 'indigo' if st == 'changeover' else 'brown'}")
        if self._amount_chip is not None:
            out, scr = self.replay.amounts(self.t), self.replay.amounts(self.t, "scrap")
            self._amount_chip.set_text("out " + " · ".join(f"{k} {v:.4g}" for k, v in out.items())
                                       + (" · scrap " + " · ".join(f"{k} {v:.3g}" for k, v in scr.items()) if scr else ""))
        dwell = {m: self.replay.dwelling(m, self.t) for m in q}
        waiting = [f"{m} {n}" + (f" (+{dwell[m]} dwelling)" if dwell[m] else "") for m, n in q.items() if n or dwell[m]]
        starved = [m for m in q if self.replay.idle_reason(m, self.t) == "not_ready"]
        no_sup = [m.id for m in self.sc.machines if self.replay.idle_reason(m.id, self.t) == "supply"]
        full = [m.id for m in gens if self.replay.machine_state(m.id, self.t) == "blocked"]
        change = [m.id for m in gens if self.replay.machine_state(m.id, self.t) == "changeover"]
        self.queue_label.text = "Queues: " + (", ".join(waiting) if waiting else "none") + (
            f" · waiting for ready parts: {', '.join(starved)}" if starved else "") + (
            f" · waiting for supplies: {', '.join(no_sup)}" if no_sup else "") + (
            f" · output full: {', '.join(full)}" if full else "") + (
            f" · changeover: {', '.join(change)}" if change else "")
