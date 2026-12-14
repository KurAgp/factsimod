"""Run tab (run settings, background simulation with progress / cancel, model check) and Results tab."""
from __future__ import annotations

from datetime import datetime

from nicegui import background_tasks, context, run, ui

from factsimod.analytics.kpi import ABC_ACTIVITIES, kpis, summarize_runs
from factsimod.engine.core import Cancelled, simulate
from factsimod.layout.validate import Issue, is_error, validate_layout
from factsimod.ui import charts
from factsimod.ui.panels import num, time_field
from factsimod.ui.replay import Replay


class RunTab:
    @ui.refreshable_method
    def run_tab(self) -> None:
        r = self.sc.run
        with ui.card().classes("w-full p-3 gap-1 shadow-none border border-slate-200"):
            ui.label("Run settings").classes("font-bold")
            with ui.row().classes("w-full no-wrap gap-1"):
                time_field("Horizon", r, "horizon", self.on_horizon, point=True).tooltip("Length of the run")
                time_field("Warm-up", r, "warmup", self.dirty, point=True).tooltip(
                    "KPIs ignore this first part of the run")
            with ui.row().classes("w-full no-wrap gap-1"):
                num("Seed", r, "seed", self.dirty, cast=int)
                num("Replications", r, "replications", self.dirty, cast=int, min=1, max=100).tooltip(
                    "Runs with seeds seed, seed+1, ...: KPIs get a 95 % confidence interval")
            with ui.row().classes("w-full no-wrap gap-1"):
                num("Part handling [m/min]", r, "part_speed", self.dirty, min=1).tooltip(
                    "Speed of parts moving on their own (no rule, no belt)")
                num("Operator carrying [m/min]", r, "operator_speed", self.dirty, min=1)
                num("WIP cost / part·h", r, "wip_cost_hour", self.dirty, min=0).tooltip(
                    "Holding cost per part and hour in the system (Results ▸ Cost)")
            ui.button("Run simulation", icon="play_arrow", on_click=self.run_sim).props(
                "color=positive no-caps").classes("w-full mt-1").tooltip("R")
            ui.label("The run happens in the background: keep editing; a progress bar and Cancel appear in the "
                     "header.").classes("text-xs text-gray-500")
        with ui.card().classes("w-full p-3 gap-1 shadow-none border border-slate-200"):
            ui.label("Model check").classes("font-bold")
            self.issue_list()

    def on_horizon(self) -> None:
        self.slider.props(f"max={self.sc.run.horizon}")
        self.dirty()

    @ui.refreshable_method
    def issue_list(self) -> None:
        if not self.issues:
            with ui.row().classes("items-center gap-1"):
                ui.icon("check_circle").classes("text-green-600")
                ui.label("No problems found.").classes("text-sm text-green-700")
            return
        n_err = sum(map(is_error, self.issues))
        if n_err:
            ui.label(f"{n_err} error(s) stop the run - fix them first.").classes("text-xs font-bold text-red-700")
        ui.label("Click a line to show the object.").classes("text-xs text-gray-500")
        for w in self.issues:
            ref = getattr(w, "ref", None)
            err = is_error(w)
            with ui.row().classes("w-full no-wrap items-start gap-2 rounded px-1 py-0.5 " +
                                  ("bg-red-50 " if err else "") +
                                  ("cursor-pointer hover:bg-red-100" if ref else "")).on(
                    "click", lambda w=w: self.goto_issue(w)):
                ui.icon("block" if err else "warning", size="xs").classes(
                    ("text-red-700" if err else "text-orange-600") + " mt-0.5")
                ui.label(str(w)).classes("text-xs flex-1 " + ("text-red-900 font-medium" if err else "text-red-800"))
                if ref:
                    ui.icon("arrow_forward", size="xs").classes("text-gray-400 mt-0.5")

    # ================================================================ running
    def start_run(self) -> None:
        """Start a run from a key or the header button without blocking the handler. The task keeps
        the caller's slot, so its notifications and result panels reach this page."""
        slot = context.slot

        async def go() -> None:
            with slot:
                await self.run_sim()
        background_tasks.create(go(), name="factsimod-run")

    def cancel_simulation(self) -> None:
        if self.running:
            self.cancel_run = True
            self.cancel_btn.props("loading")

    async def run_sim(self) -> None:
        if self.running:
            return
        try:
            self.issues = validate_layout(self.sc)  # value errors first, in plain words  # fresh check: the debounced one may lag behind an edit
        except Exception as ex:  # noqa: BLE001
            self.issues = [Issue(f"Model check failed: {ex}")]
        self.update_issue_ui()
        errs = [w for w in self.issues if is_error(w)]
        if errs:
            ui.notify(f"Can't run: {errs[0]}" + (f" ({len(errs) - 1} more error(s) in Run ▸ Model check)"
                                                  if len(errs) > 1 else ""), type="negative", multi_line=True,
                      timeout=8000)
            self.goto_issue(errs[0])
            return
        sc = self.sc.model_copy(deep=True)  # edits made during the run do not disturb it
        dump0 = self.sc.model_dump_json()
        reps = max(1, sc.run.replications)
        n_warn = len(self.issues)
        self.running, self.cancel_run, self.progress = True, False, 0.0
        self.run_box.set_visibility(True)
        self.cancel_btn.props(remove="loading")
        self.run_btn.props("loading")
        self.run_progress.set_value(0)

        def tracker(r: int):
            def prog(f: float) -> None:
                if self.cancel_run:
                    raise Cancelled()
                self.progress = (r + f * 0.9) / reps
            return prog

        try:
            res = await run.io_bound(simulate, sc, None, tracker(0))
            k = await run.io_bound(kpis, res)
            rep = None
            if reps > 1:
                rows = [k]
                for r in range(1, reps):
                    if self.cancel_run:
                        raise Cancelled()
                    rr = await run.io_bound(simulate, sc, sc.run.seed + r, tracker(r))
                    rows.append(await run.io_bound(kpis, rr))
                    self.progress = (r + 1) / reps
                rep = summarize_runs(rows)
            replay = await run.io_bound(Replay, res)
        except Cancelled:
            ui.notify("Simulation cancelled.", type="info")
            return
        except Exception as ex:  # noqa: BLE001 - shown to the user
            ui.notify(f"Simulation failed: {ex}", type="negative", multi_line=True)
            return
        finally:
            self.running = False
            self.run_box.set_visibility(False)
            self.run_btn.props(remove="loading")
        first = self.replay is None
        self.replay = replay
        self.run_at = datetime.now()
        if first:
            self.layout_tab.refresh()  # the getting-started list is done
        self.playing = False
        self.play_btn.props("icon=play_arrow")
        self.view.clear_dynamic()
        ids = [e for e, kind in replay.kind.items() if kind == "part"]
        self.follow_sel.set_options(["Off"] + ids, value="Off")
        self.slider.props(f"max={replay.horizon}")
        self.seek(0)
        self.stale.set_visibility(self.sc.model_dump_json() != dump0)
        self.show_results(k, rep)
        self.show_tab("Results")
        ui.notify(f"Simulated {len(res.log)} events" + (f" × {reps} replications" if reps > 1 else "")
                  + (f" ({n_warn} model warning(s))" if n_warn else "") + " - press Space to play",
                  type="warning" if n_warn else "positive")

    # ================================================================ results
    def show_results(self, k: dict, rep: dict | None) -> None:
        self.last_k, self.last_rep = k, rep
        b = self.baseline

        def delta(key, fmt="{:+.1f}"):
            if b and k.get(key) is not None and b.get(key) is not None:
                return "vs baseline " + fmt.format(k[key] - b[key])
            return ""

        self.results_box.clear()
        with self.results_box:
            with ui.row().classes("w-full gap-2 no-wrap"):
                self._tile("Throughput", f"{k['throughput']}", delta("throughput", "{:+d}") or
                           f"{k['throughput_per_hour']:.1f} / h")
                ct = k.get("cycle_time_mean")
                self._tile("Cycle time", f"{ct:.1f} min" if ct else "-", delta("cycle_time_mean") or "mean")
            with ui.row().classes("w-full gap-2 no-wrap"):
                self._tile("Avg WIP", f"{k['wip_mean']:.1f}", delta("wip_mean") or f"max {k['wip_max']} parts")
                self._tile("WIP at end", f"{k['wip_end']}", delta("wip_end", "{:+d}") or "parts")
            span = self.sc.run.horizon - self.sc.run.warmup
            byp = k.get("throughput_by_product") or {}
            if len(byp) > 1:
                ui.label("Finished: " + ", ".join(f"{p} {n}" for p, n in byp.items())).classes("text-sm")
            amt = k.get("amounts")
            if amt:
                ui.label("Output in amounts").classes("font-bold text-sm")
                ui.table(columns=_cols(("a", "Attribute"), ("out", "Output"), ("h", "per hour"), ("scrap", "Scrap"),
                                       ("sh", "Scrap %"), ("wip", "In system at end"), ("by", "By product")),
                         rows=[{"a": n, "out": f"{amt['output'][n]:.4g}", "h": f"{amt['output_per_hour'][n]:.4g}",
                                "scrap": f"{amt['scrap'][n]:.4g}", "sh": f"{amt['scrap_share'][n] * 100:.1f}",
                                "wip": f"{amt['balance'][n]['wip']:.4g}",
                                "by": ", ".join(f"{p_} {v.get(n, 0):.4g}" for p_, v in amt["output_by_product"].items())}
                               for n in amt["attrs"]]).props("dense flat wrap-cells").classes("w-full")
                if amt.get("scrap_by_machine"):
                    ui.label("Scrap by machine: " + "; ".join(
                        f"{m_} " + ", ".join(f"{a_} {v:.4g}" for a_, v in x.items())
                        for m_, x in amt["scrap_by_machine"].items())).classes("text-xs")
                if amt.get("bins"):
                    ui.table(columns=_cols(("m", "Scrap bin at"), ("n", "Full bins"), ("h", "per hour"),
                                           ("rec", "Recycled"), ("end", "In bin at end")),
                             rows=[{"m": m_, "n": v["bins"], "h": f"{v['bins_per_hour']:.2f}", "rec": v["recycled"],
                                    "end": ", ".join(f"{a_} {x:.3g}" for a_, x in v["in_bin_end"].items())}
                                   for m_, v in amt["bins"].items()]).props("dense flat").classes("w-full")
                    ui.label("A full bin is a part of its bin product: it waits beside the machine for its mover "
                             "(Transport legs from the machine) and goes its routing (e.g. a scrap processing station) to its exit. "
                             "Recycled: " + ", ".join(f"{a_} {v:.4g}" for a_, v in amt["recycled"].items()) + "."
                             ).classes("text-xs text-gray-500")
                gap = max((abs(b_["diff"]) for b_ in amt["balance"].values()), default=0.0)
                ui.label("Output = finished parts after warm-up, in the amounts their products carry (Products ▸ "
                         "Amounts per part). Balance over the whole run: made = output + scrap + in system"
                         + (" ✓" if gap < 1e-6 else f" (gap {gap:.3g})") + ".").classes("text-xs text-gray-500")
            if k.get("assembly"):
                ui.label("With assembly, WIP counts every physical piece while throughput counts finished "
                         "products, so Little's law is not applied. Cycle time = lead time from the first "
                         "component's arrival.").classes("text-xs text-gray-500")
            elif ct and span > 0:
                little = k["throughput"] / span * ct
                ui.label(f"Little's law check: throughput rate × cycle time = {little:.1f} parts "
                         f"(measured avg WIP {k['wip_mean']:.1f}; a big gap means the run is not in steady state)."
                         ).classes("text-xs text-gray-500")
            with ui.row().classes("items-center gap-2"):
                ui.button("Pin as baseline", icon="push_pin", on_click=self.pin_baseline).props("dense flat no-caps")
                if b:
                    ui.button("Clear", on_click=self.clear_baseline).props("dense flat no-caps")
                    ui.label("Baseline pinned: tiles show the change.").classes("text-xs text-gray-500")
                ui.button("Download (.xlsx)", icon="download", on_click=self.download_results).props(
                    "dense flat no-caps")
            if rep:
                m, h = rep["throughput"]
                ui.label(f"{self.sc.run.replications} replications: throughput {m:.1f} ± {h:.1f}"
                         + (f", avg WIP {rep['wip_mean'][0]:.1f} ± {rep['wip_mean'][1]:.1f}" if "wip_mean" in rep else "")
                         + "".join(f", {key[7:]} {v[0]:.4g} ± {v[1]:.2g}" for key, v in rep.items()
                                   if key.startswith("output_"))
                         + " (95% CI)").classes("text-sm")
            self._decision_tables(k)
            ui.plotly(charts.wip_fig(self.replay, k)).classes("w-full")
            gens = k.get("generators") or {}
            if gens:
                def m1(x):
                    return "-" if x is None else f"{x:.1f}"
                ui.label("Generators").classes("font-bold text-sm")
                ui.table(columns=_cols(("id", "Generator"), ("made", "Made"), ("blk", "Blocked n / h / %"),
                                       ("pick", "Output pick-up avg / p95 / max [min]"), ("co", "Changeovers n / %")),
                         rows=[{"id": g, "made": str(v["made"]) + (" (" + ", ".join(
                             f"{p} {n}" for p, n in v["made_by_product"].items()) + ")"
                             if len(v["made_by_product"]) > 1 else ""),
                                "blk": f"{v['blocked_n']} / {v['blocked_min'] / 60:.1f} / {v['blocked_share'] * 100:.1f}",
                                "pick": f"{m1(v['pickup_mean'])} / {m1(v['pickup_p95'])} / {m1(v['pickup_max'])}",
                                "co": f"{v['changeovers']} / {v['changeover_share'] * 100:.1f}"}
                               for g, v in gens.items()]).props("dense flat wrap-cells").classes("w-full")
                ui.label("Made = fills finished in the run (after warm-up). Blocked = every output place held a "
                         "pallet, so the generator stood. Output pick-up = a full pallet on its place until it was "
                         "taken (max includes pallets still waiting at the end).").classes("text-xs text-gray-500")
            areas = k.get("wip_areas") or {}
            if areas:
                ui.label("WIP areas").classes("font-bold text-sm")
                ui.table(columns=_cols(("id", "Area"), ("mean", "Avg"), ("max", "Max"), ("capacity", "Cap"),
                                       ("full", "Full %"), ("visits", "Parts")),
                         rows=[{"id": a, "mean": f"{v['mean']:.1f}", "max": v["max"], "capacity": v["capacity"],
                                "full": f"{v['full_share'] * 100:.0f}", "visits": v["visits"]} for a, v in areas.items()]
                         ).props("dense flat").classes("w-full")
                ruled = {a.id for a in self.sc.layout.wip_areas if a.ruled}
                idle = k.get("machine_not_ready") or {}

                def mins(x):
                    return "-" if x is None else f"{x:.0f}"
                rows = [{"id": a, "age": f"{mins(v.get('age_mean'))} / {mins(v.get('age_max'))}",
                         "wait": mins(v.get("ready_wait_mean")), "early": v.get("early_picks", 0),
                         "mixed": v.get("mixed_lanes", 0), "locked": f"{v.get('locked_share', 0) * 100:.0f}",
                         "idle": ", ".join(f"{m} {s * 100:.0f}%" for m in next(
                             (x.machines for x in self.sc.layout.wip_areas if x.id == a), []) if (s := idle.get(m))) or "-"}
                        for a, v in areas.items() if a in ruled]
                if rows:
                    ui.label("Dwell and picking").classes("font-bold text-sm")
                    ui.table(columns=_cols(("id", "Area"), ("age", "Age at pick avg / max [min]"),
                                           ("wait", "Ready wait [min]"), ("early", "Early picks"),
                                           ("mixed", "Mixed lanes"), ("locked", "Locked lanes %"),
                                           ("idle", "Machine waits (not ready)")),
                             rows=rows).props("dense flat").classes("w-full")
            conv = k.get("conveyors") or {}
            if conv:
                ui.label("Conveyors").classes("font-bold text-sm")
                ui.table(columns=_cols(("id", "Belt"), ("parts", "Parts carried"), ("ride", "Avg ride [min]")),
                         rows=[{"id": c, "parts": v["parts"], "ride": f"{v['ride_mean']:.2f}" if v["ride_mean"] else "-"}
                               for c, v in conv.items()]).props("dense flat").classes("w-full")
            asm = k.get("assembly") or {}
            if asm:
                ui.label("Assembly").classes("font-bold text-sm")
                rows = []
                for pid, v in asm.items():
                    for c, cv in v["components"].items():
                        rows.append({"p": f"{pid} ({v['kits']} kits, {v['made']} made)", "c": f"{cv['qty']} × {c}",
                                     "used": cv["used"],
                                     "wait": f"{cv['wait_mean']:.1f}" if cv["wait_mean"] is not None else "-",
                                     "lim": f"{cv['limiting'] / v['kits'] * 100:.0f} %" if v["kits"] else "-"})
                ui.table(columns=_cols(("p", "Product"), ("c", "Component"), ("used", "Used"),
                                       ("wait", "Avg kit wait [min]"), ("lim", "Limiting")),
                         rows=rows).props("dense flat wrap-cells").classes("w-full")
                ui.label("Limiting = share of kits this component completed (arrived last). A high value marks "
                         "the feeder that holds the assembly back; a long kit wait means that part arrives too early "
                         "or too often.").classes("text-xs text-gray-500")
            sup = k.get("supplies") or {}
            if sup:
                def f1(x):
                    return "-" if x is None else f"{x:.1f}"
                ui.label("Supplies").classes("font-bold text-sm")
                ui.table(columns=_cols(("s", "Item → machine"), ("d", "Deliveries"), ("by", "By"), ("u", "Used (/h)"),
                                       ("so", "Stock-out min / % / n"), ("lead", "Order → delivered [min]"),
                                       ("end", "Stock at end")),
                         rows=[{"s": f"{v['item']} → {v['machine']}", "d": v["deliveries"],
                                "by": ", ".join(f"{m_} {n}" for m_, n in v["by_mover"].items()) or "self",
                                "u": f"{v['used']:.4g} ({v['used_per_hour']:.3g})",
                                "so": f"{v['stock_out_min']:.0f} / {v['stock_out_share'] * 100:.1f} / {v['stock_outs']}",
                                "lead": f1(v["lead_mean"]), "end": f"{v['stock_end']:.4g}"} for v in sup.values()]
                         ).props("dense flat wrap-cells").classes("w-full")
                ui.label("A delivery is ordered when stock + on order reaches the reorder point. Stock-out = the "
                         "machine had a part but waited for the consumable.").classes("text-xs text-gray-500")
            tr = k.get("transport") or {}
            if tr.get("legs"):
                ui.label("Transport").classes("font-bold text-sm")
                with ui.row().classes("w-full gap-2 no-wrap"):
                    self._tile("Transport time", f"{tr['total_min'] / 60:.1f} h", "all parts, incl. load/unload")
                    self._tile("Per part", f"{tr['per_part_mean']:.1f} min" if tr.get("per_part_mean") else "-",
                               "time on the way")

                def fmt(v):
                    return f"{v:.1f}" if v is not None else "-"

                ui.table(columns=_cols(("leg", "Leg"), ("parts", "Parts"), ("trips", "Trips"), ("mean", "Transport [min]"),
                                       ("wb", "Wait batch [min]"), ("wm", "Wait mover [min]")),
                         rows=[{"leg": n.replace(">", " → "), "parts": v["parts"], "trips": v.get("trips", 0) or "-",
                                "mean": fmt(v["mean_min"]),
                                "wb": fmt(v.get("wait_batch_mean")), "wm": fmt(v.get("wait_mover_mean"))}
                               for n, v in sorted(tr["legs"].items())]).props("dense flat wrap-cells").classes("w-full")
                if tr.get("movers"):
                    drv = any(v.get("driver_wait_share") for v in tr["movers"].values())
                    cal = any(v.get("available_share", 1) < 1 - 1e-9 for v in tr["movers"].values())
                    ui.table(columns=_cols(("id", "Mover"), ("role", "Role"), ("trips", "Trips"), ("lo", "Loaded %"),
                                           ("em", "Empty %"), *((("dw", "No driver %"),) if drv else ()),
                                           *((("off", "Off %"), ("boa", "Busy of available %")) if cal else ()),
                                           ("idle", "Idle %"), ("dist", "Loaded / empty m")),
                             rows=[{"id": n, "role": v["role"].replace("_", " "), "trips": v["trips"],
                                    "lo": f"{v['loaded_share'] * 100:.0f}", "em": f"{v['empty_share'] * 100:.0f}",
                                    "dw": f"{v.get('driver_wait_share', 0) * 100:.0f}",
                                    "off": f"{(1 - v.get('available_share', 1)) * 100:.0f}",
                                    "boa": f"{v.get('busy_of_available', 0) * 100:.0f}",
                                    "idle": f"{v['idle_share'] * 100:.0f}",
                                    "dist": f"{v['loaded_m']:.0f} / {v['empty_m']:.0f}"} for n, v in tr["movers"].items()]
                             ).props("dense flat wrap-cells").classes("w-full")
                if tr.get("tasks"):
                    ui.label("Transport tasks by priority").classes("font-bold text-sm")
                    ui.table(columns=_cols(("p", "Priority"), ("n", "Tasks"), ("mean", "Wait avg [min]"),
                                           ("p95", "p95"), ("max", "max")),
                             rows=[{"p": p_, "n": v["tasks"], "mean": fmt(v["wait_mean"]), "p95": fmt(v["wait_p95"]),
                                    "max": fmt(v["wait_max"])} for p_, v in tr["tasks"].items()]
                             ).props("dense flat").classes("w-full")
                ui.label("Transport = time on the way incl. load/unload. Wait batch = time on the pile until the "
                         "batch was complete; wait mover = until someone picked it up. Operator away = the machine "
                         "stood still while its operator carried. No driver = the vehicle stood free while a task "
                         "waited and no driver was free (or its driver walked over). Task wait = from the trip being "
                         "ready until a vehicle (and driver) took it.").classes("text-xs text-gray-500")
            people = {w: v for w, v in (tr.get("people") or {}).items() if v["trips"] or v["busy_share"]}
            cal_p = any(v.get("available_share", 1) < 1 - 1e-9 for v in people.values())
            if any(v["trips"] for v in people.values()) or cal_p:
                ui.label("People").classes("font-bold text-sm")
                ui.table(columns=_cols(("id", "Worker"), ("busy", "Busy %"), ("ops", "Operations %"),
                                       ("drive", "Driving %"), ("walk", "Walk to vehicle %"), ("trips", "Trips"),
                                       *((("av", "Available %"), ("boa", "Busy of available %")) if cal_p else ())),
                         rows=[{"id": w, "busy": f"{v['busy_share'] * 100:.0f}", "ops": f"{v['ops_share'] * 100:.0f}",
                                "drive": f"{v['drive_share'] * 100:.0f}",
                                "walk": f"{v['walk_to_vehicle_share'] * 100:.1f}", "trips": v["trips"],
                                "av": f"{v.get('available_share', 1) * 100:.0f}",
                                "boa": f"{v.get('busy_of_available', 0) * 100:.0f}"}
                               for w, v in people.items()]).props("dense flat").classes("w-full")
            brk = k.get("breaks") or {}
            if brk:
                def m0(x):
                    return "-" if x is None else f"{x:.0f}"
                ui.label("Breaks").classes("font-bold text-sm")
                ui.table(columns=_cols(("id", "Calendar"), ("n", "Breaks"), ("len", "Avg [min]"),
                                       ("mv", "To move: start → end (max)"), ("mvr", "Recovery avg / max [min]"),
                                       ("q", "At machines: start → end (max)"), ("qr", "Recovery avg / max [min]")),
                         rows=[{"id": c, "n": v["windows"], "len": f"{v['minutes_mean']:.0f}",
                                "mv": f"{v['to_move_start_mean']:.1f} → {v['to_move_end_mean']:.1f} ({v['to_move_max']})",
                                "mvr": f"{m0(v['to_move_recovery_mean'])} / {m0(v['to_move_recovery_max'])}",
                                "q": f"{v['queued_start_mean']:.1f} → {v['queued_end_mean']:.1f} ({v['queued_max']})",
                                "qr": f"{m0(v['queued_recovery_mean'])} / {m0(v['queued_recovery_max'])}"}
                               for c, v in brk.items()]).props("dense flat wrap-cells").classes("w-full")
                ui.label("Per calendar: break windows of its people / vehicles / machines (staggered breaks merged), "
                         "parts waiting to be moved and parts waiting at machines at the start and end of a break, "
                         "and how long after the break the backlog took to fall back to its start level.").classes(
                    "text-xs text-gray-500")
            ui.plotly(charts.utilisation_fig(k)).classes("w-full")
            ui.plotly(charts.wait_fig(k)).classes("w-full")
            ui.plotly(charts.gantt_fig(self.replay)).classes("w-full")
            walk = k.get("worker_walk_m", {})
            if walk:
                ui.label("Worker walking distance: " + ", ".join(f"{w} {d:.0f} m" for w, d in walk.items())
                         ).classes("text-xs text-gray-600")

    def _decision_tables(self, k: dict) -> None:
        """OEE + bottleneck per machine, orders, rework and cost."""
        def pc(x):
            return "-" if x is None else f"{x * 100:.0f}"
        oee, bn = k.get("oee") or {}, (k.get("bottleneck") or {}).get("machines", {})
        main = (k.get("bottleneck") or {}).get("main")
        if oee:
            ui.label("Machines: OEE and bottleneck" + (f" - bottleneck {main}" if main else "")).classes(
                "font-bold text-sm")
            ui.table(columns=_cols(("m", "Machine"), ("oee", "OEE %"), ("a", "Avail. %"), ("p", "Perf. %"),
                                   ("q", "Quality %"), ("u", "Util. %"), ("bs", "Bottleneck sole %"),
                                   ("bf", "shifting %")),
                     rows=[{"m": m_ + (" ◀" if m_ == main else ""), "oee": pc(v["oee"]), "a": pc(v["availability"]),
                            "p": pc(v["performance"]), "q": pc(v["quality"]),
                            "u": pc(k["machine_utilisation"].get(m_)), "bs": pc(bn.get(m_, {}).get("sole")),
                            "bf": pc(bn.get(m_, {}).get("shifting"))} for m_, v in oee.items()]
                     ).props("dense flat").classes("w-full")
            ui.label("OEE = availability (planned time without failures and changeovers; breaks and planned "
                     "maintenance are not planned time) × performance (processing incl. setup / that run time; idle, "
                     "starved and blocked time are its losses) × quality (no rework, no scrap). Bottleneck: "
                     "active period method - the machine in the longest uninterrupted active period (processing, "
                     "repair, changeover) holds the line back; shifting = overlap while it moves to another "
                     "machine.").classes("text-xs text-gray-500")
        orders = k.get("orders") or {}
        if orders:
            def mn(x):
                return "-" if x is None else f"{x:.0f}"
            on = k.get("orders_on_time_share")
            ui.label(f"Orders: {k['orders_done']} / {k['orders_total']} done"
                     + (f", {on * 100:.0f} % on time, {k['orders_late']} late" if on is not None else "")).classes(
                "font-bold text-sm")
            ui.table(columns=_cols(("o", "Order"), ("p", "Products"), ("q", "Qty / out"), ("r", "Release"),
                                   ("d", "Due"), ("c", "Done at"), ("l", "Lead time"), ("late", "Lateness")),
                     rows=[{"o": o, "p": v["products"], "q": f"{v['qty']} / {v['out']}", "r": mn(v["release"]),
                            "d": mn(v["due"]), "c": mn(v["completion"]) if v["done"] else "open",
                            "l": mn(v["lead_time"]),
                            "late": "-" if v["lateness"] is None else (f"+{v['lateness']:.0f}" if v["lateness"] > 0
                                                                       else "on time")}
                           for o, v in orders.items()]).props("dense flat wrap-cells").classes("w-full")
            ui.label("Times in minutes. An order is done when every part of it (and every part assembled from "
                     "them) has left. Lateness of an open order = how far the run end is past its due time."
                     ).classes("text-xs text-gray-500")
        rt = k.get("routing") or {}
        if rt:
            ui.label("Rework and branching" + (f" - first-pass yield {k['first_pass_yield'] * 100:.1f} %"
                                               if k.get("first_pass_yield") is not None else "")).classes(
                "font-bold text-sm")
            ui.table(columns=_cols(("p", "Product"), ("rw", "Sent back"), ("parts", "Parts reworked"),
                                   ("sk", "Sent ahead"), ("mv", "Step → step"), ("fpy", "First-pass yield %")),
                     rows=[{"p": p_, "rw": v["rework"], "parts": v["reworked_parts"], "sk": v["skip"],
                            "mv": ", ".join(f"{x.replace('>', '→')} {n}" for x, n in v["moves"].items()),
                            "fpy": pc(v["first_pass_yield"])} for p_, v in rt.items()]
                     ).props("dense flat wrap-cells").classes("w-full")
        cost = k.get("cost")
        if cost:
            pp = cost["per_part"]
            with ui.row().classes("w-full gap-2 no-wrap"):
                self._tile("Cost", f"{cost['total']:,.0f}", "over the run (after warm-up)")
                self._tile("Cost per part", f"{pp:,.2f}" if pp is not None else "-", "total / finished parts")
            ui.label("Cost: " + " · ".join(f"{n} {cost[key]:,.0f}" for key, n in (
                ("machines", "machines"), ("people", "people"), ("vehicles", "vehicles"), ("material", "material"),
                ("wip_holding", "WIP holding")) if cost[key])).classes("text-xs")
            self._abc_tables(k.get("abc"), wait=bool(cost["wip_holding"]))

    @staticmethod
    def _abc_tables(abc: dict | None, wait: bool) -> None:
        """ABC unit cost per product and order, beside the average cost per part and the WIP holding."""
        if not abc or not (abc["products"] or abc["orders"]):
            return
        acts = [a for a in ABC_ACTIVITIES
                if any(g["activities"][a] for g in (*abc["products"].values(), *abc["orders"].values()))]

        def money(x):
            return "-" if x is None else f"{x:,.2f}"

        def table(groups: dict, first: str) -> None:
            cols = [("id", first), ("n", "Done"), ("u", "ABC / unit"), *((a, a.capitalize()) for a in acts)]
            if first == "Product":
                cols.append(("avg", "Average / part"))
            if wait:
                cols.append(("w", "Waiting / unit"))
            ui.table(columns=_cols(*cols), rows=[
                {"id": key, "n": g["units"], "u": money(g["unit_cost"]),
                 **{a: money(g["unit_activities"][a]) for a in acts}, "avg": money(abc["average_per_part"]),
                 "w": money(g["unit_wait"])} for key, g in groups.items()]).props("dense flat wrap-cells").classes(
                "w-full")

        ui.label("Activity based cost (ABC)").classes("font-bold text-sm")
        table(abc["products"], "Product")
        if abc["orders"]:
            table(abc["orders"], "Order")
        ui.label(f"ABC unit cost = the resource time each finished part used x the rates, over its whole history "
                 f"(assembled parts include their components) + material; idle capacity is not charged to "
                 f"products. Average per part = total cost / finished parts. Waiting (WIP) is shown beside, not "
                 f"in, the ABC cost. In the window: {abc['unallocated']:,.0f} reached no part (idle or off "
                 f"capacity, unassigned travel), {abc['unfinished']:,.0f} went to unfinished parts"
                 + (f", {abc['support']:,.0f} to scrap bins and consumable deliveries" if abc["support"] else "")
                 + ".").classes("text-xs text-gray-500")

    def pin_baseline(self) -> None:
        self.baseline = self.last_k
        ui.notify("Baseline pinned - change the layout, re-run and compare.")
        self.show_results(self.last_k, self.last_rep)

    def clear_baseline(self) -> None:
        self.baseline = None
        self.show_results(self.last_k, self.last_rep)

    @staticmethod
    def _tile(title: str, value: str, sub: str) -> None:
        with ui.card().classes("flex-1 items-center py-2 px-1 shadow-none border border-slate-200"):
            ui.label(title).classes("text-xs text-gray-500")
            ui.label(value).classes("text-lg font-bold")
            ui.label(sub).classes("text-xs text-gray-400")


def _cols(*pairs) -> list[dict]:
    return [{"name": c, "label": lab, "field": c, "align": "left"} for c, lab in pairs]
