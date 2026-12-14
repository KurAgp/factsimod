"""3D scene wrapper (NiceGUI / three.js). Knows how to DRAW a scenario, a replay frame and the
editing overlays; knows nothing about simulation logic or editing rules.

Coordinates: scenario metres map 1:1 to scene units, z is up. Two camera presets share one
orthographic camera: "2.5D" (isometric-like, from the south-east) and "Top".

Object names tell the app what was clicked or dragged:
  floor, m:<machine>, a:<area>, o:<obstacle index>, c:<conveyor>, src:<arrival index>, sink, p:<part>
Every draggable thing is a group standing on the floor (z = 0), so one drag constraint fits all.
"""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field

from nicegui import ui

from factsimod.layout.geometry import footprint
from factsimod.layout.paths import OUT_PALLET, PathService
from factsimod.scenario.models import Machine, Scenario, WipArea
from factsimod.ui.replay import Replay

STATE_COLOR = {"idle": "#f0c419", "busy": "#2e9e5b", "blocked": "#ff8c1a", "down": "#d64545", "away": "#9c27b0",
               "changeover": "#5c6bc0", "off": "#9e9e9e"}
MOVER_COLOR = {"handler": "#00897b", "forklift": "#ff6f00", "operator": "#9c27b0", "pallet_truck": "#0277bd"}
QUEUE_COLOR = "#e8a33d"
WORKER_COLOR = "#3b4cc0"
SELECT_COLOR = "#ffb300"
UNIT_Q = 0.3  # height of one queued part in the queue tower
BELT_COLOR = "#3a3f47"
RAIL_COLOR = "#9aa5b1"
CHEVRON_COLOR = "#f5c518"
FILL_OK, FILL_WARN, FILL_FULL = "#43a047", "#fb8c00", "#e53935"
BG = "#dbe2ea"
FLOOR, FLOOR_EDGE = "#efede7", "#aab3bd"
GRID_MINOR, GRID_MAJOR, OUTLINE = "#dedad0", "#c3bfb3", "#7f8a96"
WALL, WALL_CAP = "#7d8793", "#a7b0ba"
PLINTH = "#3d434b"
HAZARD = "#f2c12e"
SKIN = "#f1c9a5"
# stack light: (colour when lit, colour when off); which one is lit per machine state
LIGHTS = {"red": ("#ff3b30", "#5a2523"), "amber": ("#ffc107", "#5c4b1c"), "green": ("#2ee66b", "#1d4a2e")}
LIGHT_OF = {"busy": "green", "idle": "amber", "blocked": "amber", "away": "amber", "down": "red", "changeover": "amber",
            "off": "none"}  # off (calendar): every lamp dark
# offsets (in part widths) for parts sharing one spot; grows sideways and away from the machine (-y)
PILE = [(0, 0), (-1, 0), (1, 0), (0, -1), (-1, -1), (1, -1), (-2, 0), (2, 0), (0, -2), (-1, -2), (1, -2)]
PALLET_H = 0.45  # drawn height of one stacked level (part box 0.4 m + clearance)
NOT_READY = "#90a4ae"  # part in a min-dwell area that has not aged enough yet
KEEP_LABEL = "--fsm-keep: 1;"  # style marker: tool feedback labels stay visible when labels are hidden
# label layers: each text carries a style marker `--fsm-l-<kind>` so CSS can hide one kind
LABEL_KINDS = {"machines": "Machine names", "areas": "WIP areas and lanes", "logistics": "Belts, IN / OUT, home spots",
               "floor": "Floor rulers"}


def tag(kind: str) -> str:
    return f"--fsm-l-{kind}: 1; "
ARROW = [[-0.6, -0.14], [0.1, -0.14], [0.1, -0.4], [0.62, 0.0], [0.1, 0.4], [0.1, 0.14], [-0.6, 0.14]]


def shade(color: str, f: float) -> str:
    """Lighten (f > 0, towards white) or darken (f < 0, towards black) a #rrggbb colour."""
    c = color.lstrip("#")
    if len(c) != 6:
        return color
    rgb = [int(c[i:i + 2], 16) for i in (0, 2, 4)]
    out = [round(v + (255 - v) * f) if f > 0 else round(v * (1 + f)) for v in rgb]
    return "#" + "".join(f"{min(255, max(0, v)):02x}" for v in out)


@dataclass
class MachineViz:
    group: object
    lights: dict[str, object]
    ring: object
    tower: object
    state: str = ""


@dataclass
class SceneView:
    sc: Scenario
    on_drag_end: callable
    on_click: callable
    scene: ui.scene = field(init=False)
    machines: dict[str, MachineViz] = field(default_factory=dict)
    dynamic: dict[str, object] = field(default_factory=dict)  # parts / workers / movers
    area_fill: dict[str, object] = field(default_factory=dict)  # live occupancy bar per WIP area
    lane_pos: dict[tuple[str, int], tuple[float, float]] = field(default_factory=dict)  # lane key tag spot
    lane_tags: dict[tuple, object] = field(default_factory=dict)  # (area, lane, key, closed) -> text
    lane_shown: dict[tuple[str, int], tuple | None] = field(default_factory=dict)
    part_color: dict[str, str] = field(default_factory=dict)  # product colour of each part box
    part_look: dict[str, str] = field(default_factory=dict)  # colour the box shows now
    faded: set = field(default_factory=set)  # people / vehicles drawn faded (off by their calendar)
    overlay: list = field(default_factory=list)  # tool previews (measure line, rectangle, belt)
    sel_objs: list = field(default_factory=list)  # selection boxes
    view: str = "2.5D"
    live: bool = False  # a replay is shown: state rings visible
    labels: bool = True  # name / capacity / lane labels shown (main switch, L)
    hidden_labels: set = field(default_factory=set)  # label kinds (LABEL_KINDS) switched off one by one
    cam_size: float = 30.0

    # ------------------------------------------------------------- build
    def build(self) -> None:
        L = self.sc.layout
        self.cam_size = max(L.width, L.height) * 0.8
        cam = ui.scene.orthographic_camera(size=self.cam_size)
        self.scene = ui.scene(width=900, height=600, camera=cam, grid=False, background_color=BG,
                              on_drag_end=self.on_drag_end, on_click=self.on_click,
                              click_events=["click", "dblclick", "fsmctx"],
                              drag_constraints="z = 0", control_type="orbit"
                              ).classes("fsm-scene").style("width:100%;height:100%")
        self.scene.on("init", self._floor_drag)
        self.scene.on("init", self._zoom_to_cursor)
        self.scene.on("init", self.fit)
        self.redraw()
        self.set_view(self.view, duration=0)

    def _floor_drag(self) -> None:
        """three.js drags on a plane facing the camera; slide the dragged object along the view direction
        down to the floor, so it stays under the cursor (runs before NiceGUI's own drag handler)."""
        ui.run_javascript(f"""
            const s = getElement({self.scene.id});
            const dc = s && s.drag_controls;
            if (dc && !dc.__fsmFloor) {{
              dc.__fsmFloor = true;
              const fix = (ev) => {{
                const n = s.camera.getWorldDirection(new s.camera.position.constructor());
                if (Math.abs(n.z) < 1e-3) return;
                const p = ev.object.position, k = p.z / n.z;
                p.x -= n.x * k; p.y -= n.y * k; p.z = 0;
              }};
              for (const t of ["drag", "dragend"]) dc._listeners[t].unshift(fix);
            }}""")

    def _zoom_to_cursor(self) -> None:
        """Mouse wheel zooms towards the point under the cursor, not the view centre (also after the
        controls are rebuilt when the view preset changes)."""
        ui.run_javascript(f"""
            const s = getElement({self.scene.id});
            if (s && s.controls && !s.__fsmZoom) {{
              s.__fsmZoom = true;
              const cfg = () => {{ s.controls.zoomToCursor = true; s.controls.zoomSpeed = 1.5; }};
              const make = s.create_controls.bind(s);
              s.create_controls = (up) => {{ make(up); cfg(); }};
              cfg();
            }}""")

    def set_labels(self, on: bool) -> None:
        """Main switch for the text labels in the view (tool feedback such as the measure result stays)."""
        self.labels = on
        self.scene.classes(remove="fsm-nolabels") if on else self.scene.classes(add="fsm-nolabels")

    def set_label_kind(self, kind: str, on: bool) -> None:
        """Show / hide one kind of label (LABEL_KINDS)."""
        (self.hidden_labels.discard if on else self.hidden_labels.add)(kind)
        self.scene.classes(remove=f"fsm-hide-{kind}") if on else self.scene.classes(add=f"fsm-hide-{kind}")

    def redraw(self) -> None:
        """(Re)draw everything static for the current scenario."""
        self.scene.clear()
        self.machines.clear()
        self.dynamic.clear()
        self.area_fill.clear()
        self.lane_pos.clear()
        self.lane_tags.clear()
        self.lane_shown.clear()
        self.part_look.clear()
        self.faded.clear()
        self.overlay.clear()
        self.sel_objs.clear()
        self._ps = PathService(self.sc) if any(m.generator for m in self.sc.machines) else None
        with self.scene:
            self.scene.spot_light(distance=300, intensity=0.25).move(self.sc.layout.width / 2, -10, 60)
            self._draw_floor()
            for m in self.sc.machines:
                self._create_machine(m)

    def _draw_floor(self) -> None:
        L, s = self.sc.layout, self.scene
        W, H = L.width, L.height
        s.box(W + 0.8, H + 0.8, 0.3).move(W / 2, H / 2, -0.16).material(FLOOR_EDGE).with_name("floor")
        s.box(W, H, 0.2).move(W / 2, H / 2, -0.1).material(FLOOR).with_name("floor")
        z = 0.004
        for step, color, z_ in ((1, GRID_MINOR, z), (5, GRID_MAJOR, z + 0.002)):
            xs = [x for x in range(step, int(W) + (1 if W % step else 0), step) if x < W and (step == 5 or x % 5)]
            ys = [y for y in range(step, int(H) + (1 if H % step else 0), step) if y < H and (step == 5 or y % 5)]
            if xs:  # one zig-zag polyline per direction keeps the scene light (the turns run along the edge)
                pts = []
                for k, x in enumerate(xs):
                    a, b = (0, H) if k % 2 == 0 else (H, 0)
                    pts += [[x, a, z_], [x, b, z_]]
                s.polyline(pts).material(color)
            if ys:
                pts = []
                for k, y in enumerate(ys):
                    a, b = (0, W) if k % 2 == 0 else (W, 0)
                    pts += [[a, y, z_], [b, y, z_]]
                s.polyline(pts).material(color)
        s.polyline([[0, 0, z + 0.004], [W, 0, z + 0.004], [W, H, z + 0.004], [0, H, z + 0.004], [0, 0, z + 0.004]]
                   ).material(OUTLINE)
        ruler = tag("floor") + "font-size: 9px; color: #6b7785; font-family: monospace"
        for x in range(0, int(W) + 1, 5):
            s.text(f"{x}", ruler).move(x, -0.85, 0)
        for y in range(5, int(H) + 1, 5):
            s.text(f"{y}", ruler).move(-0.85, y, 0)
        s.text(f"floor {W:g} × {H:g} m", tag("floor") + "font-size: 10px; color: #4b5563; font-weight: 600").move(W / 2, -2.2, 0)
        for i, o in enumerate(L.obstacles):
            self._draw_obstacle(i, o)
        for a in L.wip_areas:
            self._draw_area(a)
        ps = PathService(self.sc) if L.conveyors else None
        for c in L.conveyors:
            self._draw_conveyor(ps.conveyor_points(c), c.width, c.id)
        for b in self.sc.buffers:
            s.box(1, 1, 0.15).move(b.x, b.y, 0.08).material("#c8b28c")
        self._draw_docks()
        for wp in self.sc.workers:
            self._home(f"wh:{wp.id}", wp.home_x, wp.home_y, WORKER_COLOR, f"{wp.id} home")
        for mp in self.sc.movers:
            self._home(f"mh:{mp.id}", mp.home_x, mp.home_y, MOVER_COLOR.get(mp.kind, "#00897b"), f"{mp.id} home")

    def _home(self, name: str, x: float, y: float, color: str, label: str) -> None:
        """Where idle workers / movers wait - a painted spot that can be dragged."""
        s = self.scene
        with s.group().move(x, y, 0).with_name(name).draggable():
            s.cylinder(0.55, 0.55, 0.02, 24).rotate(math.pi / 2, 0, 0).move(0, 0, 0.01).material(color, 0.35
                                                                                              ).with_name(name)
            s.cylinder(0.4, 0.4, 0.025, 24).rotate(math.pi / 2, 0, 0).move(0, 0, 0.012).material("#ffffff", 0.6
                                                                                              ).with_name(name)
            s.text(label, tag("logistics") + f"font-size: 9px; font-weight: 600; color: {shade(color, -0.3)}"
                   ).move(0, -0.75, 0.05)

    def _draw_obstacle(self, i: int, o) -> None:
        s, nm, hgt = self.scene, f"o:{i}", 2.0
        with s.group().move(o.x + o.w / 2, o.y + o.h / 2, 0).with_name(nm).draggable():
            s.box(o.w, o.h, hgt).move(0, 0, hgt / 2).material(WALL).with_name(nm)
            s.box(o.w + 0.06, o.h + 0.06, 0.08).move(0, 0, hgt + 0.04).material(WALL_CAP).with_name(nm)
            s.box(o.w + 0.1, o.h + 0.1, 0.12).move(0, 0, 0.06).material(HAZARD).with_name(nm)  # kick plate

    def _draw_docks(self) -> None:
        """IN pads (one per distinct source position) and the OUT pad, with flat arrows."""
        L, r = self.sc.layout, self.sc.run
        cx, cy = L.width / 2, L.height / 2
        seen: dict[tuple[float, float], list[int]] = {}
        for i, a in enumerate(self.sc.arrivals):
            seen.setdefault((round(a.source_x, 3), round(a.source_y, 3)), []).append(i)
        for (x, y), idx in seen.items():
            prods = ", ".join(dict.fromkeys(self.sc.arrivals[i].product for i in idx))
            self._dock(f"src:{idx[0]}", x, y, "#2f80c4", math.atan2(cy - y, cx - x), f"IN · {prods}", "#1d5f96")
        self._dock("sink", r.sink_x, r.sink_y, "#3c4650", math.atan2(r.sink_y - cy, r.sink_x - cx), "OUT", "#263038")
        mach = {m.id: m for m in self.sc.machines}
        for i, su in enumerate(self.sc.supplies):  # depots (moved in Logistics ▸ Supplies)
            m = mach.get(su.machine)
            ang = math.atan2(m.y - su.source_y, m.x - su.source_x) if m else 0.0
            self._dock(f"dep:{i}", su.source_x, su.source_y, "#8d6e63", ang, f"{su.item} → {su.machine}", "#4e342e",
                       drag=False)

    def _dock(self, name: str, x: float, y: float, color: str, ang: float, label: str, text_color: str,
              drag: bool = True) -> None:
        s = self.scene
        ang = round(ang / (math.pi / 2)) * (math.pi / 2)  # arrows follow the floor axes
        g = s.group().move(x, y, 0).with_name(name)
        with g.draggable() if drag else g:
            s.box(1.8, 1.8, 0.05).move(0, 0, 0.025).material(color).with_name(name)
            s.box(1.9, 1.9, 0.03).move(0, 0, 0.015).material(HAZARD).with_name(name)
            s.extrusion(ARROW, 0.02).move(0, 0, 0.05).rotate(0, 0, ang).material("#ffffff", 0.9).with_name(name)
            s.text(label, tag("logistics") + f"font-size: 10px; font-weight: 700; color: {text_color}; "
                          "background: rgba(255,255,255,.7);"
                          "padding: 0 4px; border-radius: 3px").move(0, 0, 0.9)

    def _draw_area(self, a: WipArea) -> None:
        """Painted floor zone with tape border and slot marks + live fill bar along the front edge."""
        s, nm, z = self.scene, f"a:{a.id}", 0.012
        with s.group().move(a.x + a.w / 2, a.y + a.h / 2, 0).with_name(nm).draggable():
            s.box(a.w, a.h, 0.02).move(0, 0, z).material(a.color, 0.22).with_name(nm)
            t = 0.1  # floor tape
            for (bx, by, bw, bh) in ((0, -a.h / 2 + t / 2, a.w, t), (0, a.h / 2 - t / 2, a.w, t),
                                     (-a.w / 2 + t / 2, 0, t, a.h), (a.w / 2 - t / 2, 0, t, a.h)):
                s.box(bw, bh, 0.012).move(bx, by, z + 0.012).material(a.color).with_name(nm)
            ox, oy = a.x + a.w / 2, a.y + a.h / 2
            for (sx, sy, sw, sh) in a.aisles():  # aisles: grey walkway stripes
                s.box(sw, sh, 0.006).move(sx + sw / 2 - ox, sy + sh / 2 - oy, z + 0.013).material("#b0bec5", 0.8
                                                                                                 ).with_name(nm)
            pw, ph, f = a.slot_w, a.slot_h, 0.05  # empty place = thin white frame of pallet size
            n_used = math.ceil(a.size() / a.levels)
            for p in a.floor_places()[:n_used]:
                cx, cy = p.x - ox, p.y - oy
                for (bx, by, bw, bh) in ((0, -ph / 2 + f / 2, pw, f), (0, ph / 2 - f / 2, pw, f),
                                         (-pw / 2 + f / 2, 0, f, ph), (pw / 2 - f / 2, 0, f, ph)):
                    s.box(bw, bh, 0.006).move(cx + bx, cy + by, z + 0.014).material("#ffffff", 0.8).with_name(nm)
            lv = f" · {a.levels} levels" if a.levels > 1 else ""
            s.text(f"{a.id} · cap {a.size()}{lv}", tag("areas") + f"font-size: 10px; font-weight: 700; color: {shade(a.color, -0.3)}"
                   ).move(0, a.h / 2 + 0.45, 0.3)
        s.box(a.w, 0.25, 0.05).move(a.x + a.w / 2, a.y - 0.25, 0.02).material("#cfd8dc")
        bar = s.box(a.w, 0.25, 0.08).material(FILL_OK).visible(False)
        bar.move(a.x, a.y - 0.25, 0.04)
        self.area_fill[a.id] = (bar, a)
        if a.uses_lanes:  # lane key tags float over the first place of each lane during replay
            for p in a.floor_places():
                if p.pos == 1:
                    self.lane_pos[(a.id, p.lane)] = (p.x, p.y)

    def _draw_conveyor(self, pts: list[tuple[float, float]], width: float, cid: str) -> None:
        """Belt on legs with side rails and yellow chevrons pointing in travel direction."""
        s, h, nm = self.scene, 0.55, f"c:{cid}"
        for (x0, y0), (x1, y1) in itertools.pairwise(pts):
            L = math.dist((x0, y0), (x1, y1))
            if L < 1e-6:
                continue
            ang = math.atan2(y1 - y0, x1 - x0)
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            ux, uy = math.cos(ang), math.sin(ang)
            nx_, ny_ = -uy, ux
            s.box(L + width, width, 0.1).move(cx, cy, h - 0.05).rotate(0, 0, ang).material(BELT_COLOR).with_name(nm)
            for sgn in (-1, 1):
                off = sgn * (width / 2 + 0.03)
                s.box(L + width, 0.06, 0.14).move(cx + nx_ * off, cy + ny_ * off, h).rotate(0, 0, ang
                                                                                        ).material(RAIL_COLOR).with_name(nm)
            n_legs = max(2, int(L // 2.0) + 1)
            for k in range(n_legs):
                f = k / (n_legs - 1)
                lx, ly = x0 + f * (x1 - x0), y0 + f * (y1 - y0)
                s.box(0.08, width * 0.8, h - 0.1).move(lx, ly, (h - 0.1) / 2).rotate(0, 0, ang
                                                                                    ).material("#5f6b78").with_name(nm)
            for k in range(int(L // 1.2) + 1):
                f = (k + 0.5) * min(1.2, L) / L if L >= 1.2 else 0.5
                if f > 1:
                    break
                px, py = x0 + f * (x1 - x0), y0 + f * (y1 - y0)
                tip = [px + 0.2 * ux, py + 0.2 * uy, h + 0.01]
                l_ = [px - 0.1 * ux + 0.2 * nx_, py - 0.1 * uy + 0.2 * ny_, h + 0.01]
                r_ = [px - 0.1 * ux - 0.2 * nx_, py - 0.1 * uy - 0.2 * ny_, h + 0.01]
                s.polyline([l_, tip, r_]).material(CHEVRON_COLOR)
        (x0, y0), (x1, y1) = pts[0], pts[1] if len(pts) > 1 else pts[0]
        s.text(cid, tag("logistics") + "font-size: 10px; font-weight: 600; color: #fff; background: rgba(58,63,71,.8); padding: 0 4px;"
                    "border-radius: 3px").move((x0 + x1) / 2, (y0 + y1) / 2, h + 0.5)

    # ---------------------------------------------------------- machines
    def _create_machine(self, m: Machine) -> None:
        """Machine = group (origin: centre on the floor, rotated with the machine): plinth, body, top
        cover, door, control panel, hazard stripe on the access side, stack light, queue tower."""
        s, t, nm = self.scene, self.sc.machine_type(m.type), f"m:{m.id}"
        w, d, H = t.w, t.h, max(0.5, t.height)
        body_h = H - 0.18
        with s.group().with_name(nm).draggable() as g:
            ring = s.box(w + 0.6, d + 0.6, 0.01).move(0, 0, 0.004).material(STATE_COLOR["busy"], 0.7
                                                                             ).with_name(nm).visible(False)
            s.box(w + 0.16, d + 0.16, 0.12).move(0, 0, 0.06).material(PLINTH).with_name(nm)
            s.box(w, d, body_h).move(0, 0, 0.12 + body_h / 2).material(t.color).with_name(nm)
            s.box(max(0.1, w - 0.16), max(0.1, d - 0.16), 0.06).move(0, 0, H - 0.03).material(shade(t.color, 0.35)
                                                                                           ).with_name(nm)
            s.box(w * 0.5, 0.04, body_h * 0.55).move(-w * 0.14, -d / 2 - 0.02, 0.12 + body_h * 0.48
                                                       ).material(shade(t.color, -0.35)).with_name(nm)
            px = min(w / 2 - 0.22, w * 0.3)
            s.box(0.32, 0.1, 0.42).move(px, -d / 2 - 0.05, 0.12 + body_h * 0.6).material("#263238").with_name(nm)
            s.box(0.22, 0.012, 0.13).move(px, -d / 2 - 0.106, 0.12 + body_h * 0.6 + 0.06).material("#4fc3f7"
                                                                                                  ).with_name(nm)
            n_t = max(3, int(w * 0.7 / 0.22) | 1)  # yellow / black safety marking on the access side
            tw = w * 0.7 / n_t
            for k in range(n_t):
                s.box(tw, 0.16, 0.012).move(-w * 0.35 + (k + 0.5) * tw, -d / 2 - 0.4, 0.006).material(
                    HAZARD if k % 2 == 0 else "#263238").with_name(nm)
            lx, ly = w / 2 - 0.18, d / 2 - 0.18
            s.cylinder(0.035, 0.035, 0.42, 8).rotate(math.pi / 2, 0, 0).move(lx, ly, H + 0.21).material("#9e9e9e"
                                                                                                    ).with_name(nm)
            lights = {}
            for k, name in enumerate(("green", "amber", "red")):
                lights[name] = s.cylinder(0.1, 0.1, 0.13, 12).rotate(math.pi / 2, 0, 0).move(
                    lx, ly, H + 0.42 + 0.07 + k * 0.14).material(LIGHTS[name][1]).with_name(nm)
            s.cylinder(0.1, 0.1, 0.03, 12).rotate(math.pi / 2, 0, 0).move(lx, ly, H + 0.42 + 0.44).material(
                "#37474f").with_name(nm)
            tower = s.box(0.4, 0.4, UNIT_Q).move(-w / 2 - 0.45, -d / 2 + 0.25, UNIT_Q / 2).material(QUEUE_COLOR
                                                                                                ).visible(False)
            s.text(m.id + (" · gen" if m.generator else ""),
                   tag("machines") + "font-size: 11px; font-weight: 700; color: #1f2933; background: rgba(255,255,255,.78);"
                   "padding: 0 5px; border-radius: 4px; box-shadow: 0 1px 2px rgba(0,0,0,.2)").move(0, 0, H + 1.25)
            if m.generator and m.output_slots and getattr(self, "_ps", None) is not None:
                self._draw_outputs(m, nm)
        self.machines[m.id] = MachineViz(g, lights, ring, tower)
        self.place_machine(m)

    def _draw_outputs(self, m: Machine, nm: str) -> None:
        """A generator's output pallet places: dark tape frames beside it, inside its group (machine-local
        coordinates, so they follow a drag; exact again after the next redraw)."""
        s, f, pw = self.scene, 0.05, OUT_PALLET
        c, sn = math.cos(math.radians(m.rotation)), math.sin(math.radians(m.rotation))
        for k, (x, y) in enumerate(self._ps.output_places(m.id, m.output_slots)):
            dx, dy = x - m.x, y - m.y
            lx, ly = c * dx + sn * dy, -sn * dx + c * dy
            for (bx, by, bw, bh) in ((0, -pw / 2 + f / 2, pw, f), (0, pw / 2 - f / 2, pw, f),
                                     (-pw / 2 + f / 2, 0, f, pw), (pw / 2 - f / 2, 0, f, pw)):
                s.box(bw, bh, 0.008).move(lx + bx, ly + by, 0.01).material("#455a64").with_name(nm)
            if k == 0:
                s.text("out", tag("machines") + "font-size: 8px; color: #455a64").move(lx, ly - pw / 2 - 0.2, 0.05)

    def place_machine(self, m: Machine) -> None:
        """Move and turn a machine's group to its (x, y, rotation)."""
        v = self.machines[m.id]
        v.group.move(m.x, m.y, 0).rotate(0, 0, math.radians(m.rotation))

    def add_machine(self, m: Machine) -> None:
        with self.scene:
            self._create_machine(m)

    def remove_machine(self, mid: str) -> None:
        self.machines.pop(mid).group.delete()

    # ---------------------------------------------------------- selection + overlays
    def select(self, items: list) -> None:
        """Draw an amber wire box around each selected object (Machine, WipArea, Rect, conveyor points,
        or ("point", x, y) for sources / sink)."""
        for o in self.sel_objs:
            o.delete()
        self.sel_objs.clear()
        with self.scene:
            for obj in items:
                if isinstance(obj, tuple) and obj and obj[0] == "path":  # conveyor: trace it
                    pts = obj[1]
                    self.sel_objs.append(self.scene.polyline([[x, y, 0.72] for x, y in pts]).material(SELECT_COLOR))
                    for x, y in pts:
                        self.sel_objs.append(self.scene.box(0.25, 0.25, 0.25).move(x, y, 0.72).material(SELECT_COLOR))
                    continue
                box = self._sel_box(obj)
                if box:
                    x, y, z, w, d, h = box
                    self.sel_objs.append(self.scene.box(w, d, h, wireframe=True).move(x, y, z).material(SELECT_COLOR))
                    self.sel_objs.append(self.scene.box(w, d, 0.01).move(x, y, 0.008).material(SELECT_COLOR, 0.25))

    def _sel_box(self, obj):
        if isinstance(obj, Machine):
            t = self.sc.machine_type(obj.type)
            w, d = footprint(t, obj)
            H = max(0.5, t.height) + 1.0
            return obj.x, obj.y, H / 2, w + 0.5, d + 0.5, H
        if isinstance(obj, WipArea) or hasattr(obj, "w") and hasattr(obj, "h") and hasattr(obj, "x"):
            hgt = 2.2 if not isinstance(obj, WipArea) else 0.3
            return obj.x + obj.w / 2, obj.y + obj.h / 2, hgt / 2, obj.w + 0.3, obj.h + 0.3, hgt
        if isinstance(obj, tuple) and obj and obj[0] == "point":
            return obj[1], obj[2], 0.25, 2.1, 2.1, 0.5
        if isinstance(obj, tuple) and obj and obj[0] == "path":
            xs, ys = [p[0] for p in obj[1]], [p[1] for p in obj[1]]
            return (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, 0.4, max(xs) - min(xs) + 1, max(ys) - min(ys) + 1, 0.8
        return None

    def clear_overlay(self) -> None:
        for o in self.overlay:
            o.delete()
        self.overlay.clear()

    def overlay_marker(self, x: float, y: float, color: str = "#e91e63") -> None:
        with self.scene:
            self.overlay.append(self.scene.cylinder(0.0, 0.25, 0.6, 12).rotate(-math.pi / 2, 0, 0).move(x, y, 0.3
                                                                                                    ).material(color))
            self.overlay.append(self.scene.cylinder(0.35, 0.35, 0.01, 16).rotate(math.pi / 2, 0, 0).move(x, y, 0.01
                                                                                                     ).material(color, 0.4))

    def overlay_rect(self, x0: float, y0: float, x1: float, y1: float, color: str = "#e91e63") -> None:
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        with self.scene:
            self.overlay.append(self.scene.box(max(x1 - x0, 0.05), max(y1 - y0, 0.05), 0.05).move(
                (x0 + x1) / 2, (y0 + y1) / 2, 0.03).material(color, 0.35))

    def overlay_path(self, pts: list[tuple[float, float]], color: str = "#e91e63", label: str | None = None,
                     z: float = 0.08, dashed: bool = False) -> None:
        if len(pts) < 2:
            return
        with self.scene:
            self.overlay.append(self.scene.polyline([[x, y, z] for x, y in pts], dashed=dashed, dash_size=0.4,
                                                    gap_size=0.25).material(color))
            for x, y in pts:
                self.overlay.append(self.scene.box(0.18, 0.18, 0.18).move(x, y, z).material(color))
            if label:
                (xa, ya), (xb, yb) = pts[-2], pts[-1]
                self.overlay.append(self.scene.text(label, f"{KEEP_LABEL} font-size: 12px; font-weight: 700; color: #fff;"
                                                           f"background: {color}; padding: 1px 6px; border-radius: 4px"
                                                    ).move((xa + xb) / 2, (ya + yb) / 2, 0.8))

    # ------------------------------------------------------------ camera
    def set_view(self, view: str, duration: float = 0.5) -> None:
        self.view = view
        L = self.sc.layout
        cx, cy, d = L.width / 2, L.height / 2, max(L.width, L.height)
        if view == "Top":
            self.scene.move_camera(cx, cy, 80, cx, cy, 0, 0, 1, 0, duration=duration)
        else:
            self.scene.move_camera(cx + d * 0.55, cy - d * 0.8, d * 0.85, cx, cy, 0, 0, 0, 1, duration=duration)

    def fit(self) -> None:
        """Reset the view and zoom so the whole floor (with rulers) fits the current canvas shape."""
        L = self.sc.layout
        self.set_view(self.view, duration=0)
        self._zoom_box(-1.6, -2.6, L.width + 1.0, L.height + 1.0)

    def zoom_to(self, x0: float, y0: float, x1: float, y1: float) -> None:
        """Centre the view on the floor rectangle and zoom so it just fills the canvas (min 4 m across)."""
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        hw, hh = max(x1 - x0, 4.0) / 2, max(y1 - y0, 4.0) / 2
        self.follow(cx, cy)
        self._zoom_box(cx - hw, cy - hh, cx + hw, cy + hh)

    def _zoom_box(self, x0: float, y0: float, x1: float, y1: float) -> None:
        """Set the camera zoom so the box (floor up to 2.5 m high) fits the canvas around the current target."""
        corners = [[x, y, z] for x in (x0, x1) for y in (y0, y1) for z in (0.0, 2.5)]
        ui.run_javascript(f"""
            const s = getElement({self.scene.id});
            if (s && s.camera) {{
              const cam = s.camera, V = cam.position.constructor;
              cam.zoom = 1; cam.updateProjectionMatrix(); cam.updateMatrixWorld();
              let x0 = 1e9, x1 = -1e9, y0 = 1e9, y1 = -1e9;
              for (const c of {corners}) {{
                const v = new V(...c).project(cam);
                x0 = Math.min(x0, v.x); x1 = Math.max(x1, v.x); y0 = Math.min(y0, v.y); y1 = Math.max(y1, v.y);
              }}
              const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;  // box centre off the view centre: allow for it
              cam.zoom = 0.94 * Math.min(2 / (x1 - x0 + 2 * Math.abs(cx)), 2 / (y1 - y0 + 2 * Math.abs(cy)));
              cam.updateProjectionMatrix();
            }}""")

    def follow(self, x: float, y: float) -> None:
        """Centre the camera on (x, y) keeping the current view angle."""
        L = self.sc.layout
        d = max(L.width, L.height)
        off = (0.0, 0.0, 80.0) if self.view == "Top" else (d * 0.55, -d * 0.8, d * 0.85)
        up = (0, 1, 0) if self.view == "Top" else (0, 0, 1)
        self.scene.move_camera(x + off[0], y + off[1], off[2], x, y, 0, *up, duration=0)

    # ------------------------------------------------------------ replay
    def clear_dynamic(self) -> None:
        for obj in self.dynamic.values():
            obj.delete()
        self.dynamic.clear()
        self.live = False
        for v in self.machines.values():
            for name, lamp in v.lights.items():
                lamp.material(LIGHTS[name][1])
            v.ring.visible(False)
            v.tower.visible(False)
            v.state = ""
        for bar, _ in self.area_fill.values():
            bar.visible(False)
        for tag in self.lane_tags.values():
            tag.visible(False)
        self.lane_shown.clear()
        self.part_look.clear()
        self.faded.clear()

    def render(self, replay: Replay, t: float) -> dict[str, int]:
        """Draw the world at time t. Returns queue lengths per machine."""
        self.live = True
        queues: dict[str, int] = {}
        for mid, v in self.machines.items():
            st = replay.machine_state(mid, t)
            if st != v.state:
                lit = LIGHT_OF.get(st, "amber")
                for name, lamp in v.lights.items():
                    lamp.material(LIGHTS[name][0] if name == lit else LIGHTS[name][1])
                v.ring.material(STATE_COLOR[st], 0.7).visible(st != "idle")  # no ring = idle
                v.state = st
            q = replay.tower_len(mid, t)
            queues[mid] = q
            if q > 0:
                v.tower.scale(1, 1, q)
                v.tower.move(v.tower.x, v.tower.y, UNIT_Q * q / 2)
            v.tower.visible(q > 0)
        for aid, (bar, a) in self.area_fill.items():
            n, cap = replay.area_count(aid, t), a.size()
            f = min(1.0, n / cap) if cap else 0.0
            color = FILL_FULL if n >= cap else FILL_WARN if f >= 0.75 else FILL_OK
            bar.visible(n > 0).material(color).scale(max(f, 1e-3), 1, 1).move(a.x + a.w * f / 2, a.y - 0.25, 0.04)
        self._lane_tags(replay, t)
        carriers: dict[tuple[int, int], tuple[float, float, float, str]] = {}  # where movers are: parts ride along
        for ent in replay.tracks:
            kind = replay.kind[ent]
            if kind == "part":
                continue
            p = replay.position(ent, t)
            obj = self.dynamic.get(ent)
            if p is None:
                if obj is not None:
                    obj.visible(False)
                continue
            if obj is None:
                obj = self._create_dynamic(replay, ent)
            role = replay.role.get(ent, "worker") if kind == "mover" else "worker"
            hd = replay.heading(ent, t)
            obj.visible(True).move(p[0], p[1], 0)
            if hd is not None:
                obj.rotate(0, 0, round(hd, 2))
            self._fade(ent, obj, replay.off_reason(ent, t) is not None)
            if kind == "mover":
                carriers[(round(p[0] * 20), round(p[1] * 20))] = (p[0], p[1], hd or 0.0, role)
        stacks: dict[tuple[int, int], int] = {}
        for ent in replay.tracks:
            if replay.kind[ent] != "part":
                continue
            p = replay.position(ent, t)
            obj = self.dynamic.get(ent)
            if p is None:
                if obj is not None:
                    obj.visible(False)
                continue
            if obj is None:
                obj = self._create_dynamic(replay, ent)
            key = (round(p[0] * 4), round(p[1] * 4))
            k = stacks.get(key, 0)
            stacks[key] = k + 1
            lvl = replay.parked_level(ent, t)
            out = replay.output_state(ent, t)
            if out is not None:  # on a generator output place: on the floor, light while it fills
                self._look(ent, obj, shade(self.part_color.get(ent, "#f2a541"), 0.55) if out == "filling" else None)
                obj.visible(True).move(p[0], p[1], 0.2)
                continue
            self._look(ent, obj, NOT_READY if lvl is not None and replay.part_ready(ent, t) is False else None)
            car = carriers.get((round(p[0] * 20), round(p[1] * 20)))
            if car is not None:  # riding with a forklift (on the forks) or a handler (in front)
                x, y, hd, role = car
                reach = {"forklift": 1.15, "pallet_truck": 0.95}.get(role, 0.45)
                lvl, col = divmod(k, 2)
                side = (col - 0.5) * 0.52
                obj.visible(True).move(x + math.cos(hd) * reach - math.sin(hd) * side,
                                       y + math.sin(hd) * reach + math.cos(hd) * side,
                                       {"forklift": 0.32, "pallet_truck": 0.25}.get(role, 0.75) + lvl * 0.42)
                continue
            if lvl is not None:  # parked on a WIP-area place: stand on the floor or on the pallet below
                stacks[key] = k
                obj.visible(True).move(p[0], p[1], 0.2 + (lvl - 1) * PALLET_H)
                continue
            # parts sharing a spot (queue at a machine, source) form a small 3x3 pile instead of one box
            ox, oy = PILE[k % len(PILE)]
            lvl = k // len(PILE)
            obj.visible(True).move(p[0] + ox * 0.55, p[1] + oy * 0.55, 0.95 + lvl * 0.42)
        return queues

    def _fade(self, ent: str, obj, on: bool) -> None:
        """Draw a person / vehicle see-through while it is off (break, off shift); only on change."""
        if on == (ent in self.faded):
            return
        stack = list(obj.children)
        while stack:
            c = stack.pop()
            stack.extend(c.children)
            if not hasattr(c, "_fsm_op"):
                c._fsm_op = c.opacity
            c.material(c.color, c._fsm_op * 0.25 if on else c._fsm_op)
        (self.faded.add if on else self.faded.discard)(ent)

    def _look(self, ent: str, obj, color: str | None) -> None:
        """Paint a part box `color` (None = its product colour), only when it changes."""
        want = color or self.part_color.get(ent, "#f2a541")
        if self.part_look.get(ent) != want:
            obj.material(want)
            self.part_look[ent] = want

    def _lane_tags(self, replay: Replay, t: float) -> None:
        """Show the key each lane holds (and whether it is closed) over its first place."""
        for (aid, lane), (x, y) in self.lane_pos.items():
            key, closed = replay.lane_state(aid, lane, t)
            want = None if key is None else (key, closed)
            cur = self.lane_shown.get((aid, lane))
            if want == cur:
                continue
            if cur is not None:
                self.lane_tags[(aid, lane, *cur)].visible(False)
            if want is not None:
                lt = self.lane_tags.get((aid, lane, *want))
                if lt is None:
                    with self.scene:
                        label = (key or f"lane {lane}") + (" · closed" if closed else "")
                        bg = "rgba(55,71,79,.85)" if closed else "rgba(255,255,255,.85)"
                        fg = "#fff" if closed else "#37474f"
                        lt = self.scene.text(label, tag("areas") + f"font-size: 9px; font-weight: 600; color: {fg}; "
                                             f"background: {bg}; padding: 0 3px; border-radius: 3px").move(x, y, 1.3)
                    self.lane_tags[(aid, lane, *want)] = lt
                lt.visible(True)
            self.lane_shown[(aid, lane)] = want

    def _person(self, color: str) -> object:
        s = self.scene
        with s.group() as g:
            s.cylinder(0.3, 0.3, 0.01, 16).rotate(math.pi / 2, 0, 0).move(0, 0, 0.005).material("#000000", 0.18)
            s.capsule(0.2, 0.75, 4, 12).rotate(math.pi / 2, 0, 0).move(0, 0, 0.6).material(color)
            s.box(0.14, 0.3, 0.12).move(0.16, 0, 0.95).material(shade(color, -0.25))  # arms / chest front
            s.sphere(0.16, 16, 12).move(0, 0, 1.36).material(SKIN)
            s.cylinder(0.15, 0.19, 0.1, 16).rotate(math.pi / 2, 0, 0).move(0, 0, 1.48).material(HAZARD)
        return g

    def _forklift(self) -> object:
        """Forklift drawn along local +x (forks at the front)."""
        s, c = self.scene, MOVER_COLOR["forklift"]
        with s.group() as g:
            s.box(2.1, 1.1, 0.01).move(0.25, 0, 0.005).material("#000000", 0.18)
            s.box(1.2, 0.9, 0.45).move(-0.05, 0, 0.42).material(c)
            s.box(0.38, 0.94, 0.62).move(-0.62, 0, 0.5).material(shade(c, -0.35))
            s.box(0.34, 0.42, 0.3).move(-0.2, 0, 0.8).material("#212121")
            for px in (0.25, -0.45):
                for py in (-0.4, 0.4):
                    s.cylinder(0.03, 0.03, 1.35, 6).rotate(math.pi / 2, 0, 0).move(px, py, 1.3).material("#37474f")
            s.box(0.85, 0.9, 0.05).move(-0.1, 0, 1.98).material("#37474f")
            for py in (-0.3, 0.3):
                s.box(0.08, 0.08, 2.0).move(0.62, py, 1.0).material("#455a64")
            s.box(0.08, 0.68, 0.08).move(0.62, 0, 1.96).material("#455a64")
            s.box(0.06, 0.7, 0.4).move(0.68, 0, 0.32).material("#263238")
            for py in (-0.2, 0.2):
                s.box(0.9, 0.1, 0.05).move(1.15, py, 0.1).material("#90a4ae")
            for px in (0.35, -0.5):
                for py in (-0.42, 0.42):
                    s.cylinder(0.2, 0.2, 0.16, 14).move(px, py, 0.2).material("#212121")
        return g

    def _pallet_truck(self) -> object:
        """Electric pallet truck drawn along local +x (forks at the front, tiller and driver behind)."""
        s, c = self.scene, MOVER_COLOR["pallet_truck"]
        with s.group() as g:
            s.box(1.9, 0.8, 0.01).move(0.3, 0, 0.005).material("#000000", 0.18)
            s.box(0.55, 0.75, 0.75).move(-0.25, 0, 0.42).material(c)  # battery / drive unit
            s.box(0.08, 0.08, 0.6).rotate(0, -0.5, 0).move(-0.62, 0, 0.95).material("#37474f")  # tiller
            s.box(0.12, 0.45, 0.06).move(-0.75, 0, 1.22).material("#263238")
            for py in (-0.2, 0.2):
                s.box(1.1, 0.16, 0.08).move(0.55, py, 0.08).material("#90a4ae")  # forks
            s.cylinder(0.12, 0.12, 0.1, 12).move(-0.25, 0, 0.12).material("#212121")
        return g

    def _create_dynamic(self, replay: Replay, ent: str):
        with self.scene:
            kind = replay.kind[ent]
            if kind == "worker":
                obj = self._person(WORKER_COLOR)
            elif kind == "mover":
                role = replay.role.get(ent, "handler")
                obj = (self._forklift() if role == "forklift" else self._pallet_truck() if role == "pallet_truck"
                       else self._person(MOVER_COLOR[role]))
            else:
                prod = next((p for p in self.sc.products if p.id == replay.product.get(ent)), None)
                self.part_color[ent] = prod.color if prod else "#f2a541"
                obj = self.scene.box(0.5, 0.5, 0.4).material(self.part_color[ent]).with_name(f"p:{ent}")
                self.part_look[ent] = self.part_color[ent]
        self.dynamic[ent] = obj
        return obj
