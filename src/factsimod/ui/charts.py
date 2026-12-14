"""Plotly figures built from KPI dicts and the replay (no simulation logic here)."""
from __future__ import annotations

import plotly.graph_objects as go

from factsimod.ui.replay import Replay

LAYOUT = dict(margin=dict(l=60, r=10, t=30, b=30), height=240, template="plotly_white")


def utilisation_fig(k: dict) -> go.Figure:
    util, down = k.get("machine_utilisation", {}), k.get("machine_downtime", {})
    gens = k.get("generators") or {}
    avail = k.get("machine_available") or {}
    ids = list(util)
    fig = go.Figure([
        go.Bar(name="Busy", x=ids, y=[util[i] * 100 for i in ids], marker_color="#2e9e5b"),
        go.Bar(name="Blocked", x=ids, y=[k.get("machine_blocked", {}).get(i, 0) * 100 for i in ids],
               marker_color="#e0a800"),
        go.Bar(name="Down", x=ids, y=[down.get(i, 0) * 100 for i in ids], marker_color="#d64545"),
    ] + ([go.Bar(name="Operator away", x=ids, y=[k["machine_away"].get(i, 0) * 100 for i in ids],
                 marker_color="#9c27b0")] if any(k.get("machine_away", {}).values()) else [])
      + ([go.Bar(name="Changeover", x=ids, y=[gens.get(i, {}).get("changeover_share", 0) * 100 for i in ids],
                 marker_color="#5c6bc0")] if any(g.get("changeover_min") for g in gens.values()) else [])
      + ([go.Bar(name="Off (calendar)", x=ids, y=[(1 - avail.get(i, 1.0)) * 100 for i in ids],
                 marker_color="#9e9e9e")] if any(v < 1 - 1e-9 for v in avail.values()) else []))
    fig.update_layout(title="Machine utilisation (%)", barmode="stack", yaxis_range=[0, 100], **LAYOUT)
    return fig


def wait_fig(k: dict) -> go.Figure:
    w = k.get("wait_mean_by_machine", {})
    fig = go.Figure(go.Bar(x=list(w), y=list(w.values()), marker_color="#e8a33d"))
    fig.update_layout(title="Mean queue wait (min)", **LAYOUT)
    return fig


def gantt_fig(replay: Replay) -> go.Figure:
    fig = go.Figure()
    for name, src, color in (("Busy", replay.busy, "#2e9e5b"), ("Blocked", replay.blocked, "#e0a800"),
                               ("Down", replay.down, "#d64545"), ("Changeover", replay.changeover, "#5c6bc0"),
                               ("Off", {m: [(a, b) for a, b, _ in v] for m, v in replay.off.items()
                                        if m in replay.busy or m in {x.id for x in replay.res.scenario.machines}},
                                "#bdbdbd")):
        ys, bases, widths = [], [], []
        for mid, ivs in src.items():
            for a, b in ivs:
                ys.append(mid), bases.append(a), widths.append(min(b, replay.horizon) - a)
        fig.add_bar(name=name, y=ys, base=bases, x=widths, orientation="h", marker_color=color)
    fig.update_layout(title="Machine timeline (min)", barmode="overlay", xaxis_range=[0, replay.horizon],
                      **{**LAYOUT, "height": 320})
    fig.update_yaxes(autorange="reversed")
    return fig


def _step_xy(ts: list[float], ns: list[int], horizon: float) -> tuple[list[float], list[int]]:
    xs, ys = [0.0], [0]
    for t, n in zip(ts, ns):
        if t > horizon:
            break
        xs.append(t)
        ys.append(n)
    xs.append(horizon)
    ys.append(ys[-1])
    return xs, ys


def wip_fig(replay: Replay, k: dict) -> go.Figure:
    """Parts in the system and in process over time, plus one line per WIP area."""
    fig = go.Figure()
    x, y = _step_xy(replay.wip_t, replay.wip_n, replay.horizon)
    fig.add_scatter(x=x, y=y, name="In system", line_shape="hv", line_color="#3b4cc0", fill="tozeroy",
                    fillcolor="rgba(59,76,192,0.12)")
    x, y = _step_xy(replay.proc_t, replay.proc_n, replay.horizon)
    fig.add_scatter(x=x, y=y, name="In process", line_shape="hv", line_color="#2e9e5b")
    for a in replay.res.scenario.layout.wip_areas:
        x, y = _step_xy(replay.area_t.get(a.id, []), replay.area_n.get(a.id, []), replay.horizon)
        fig.add_scatter(x=x, y=y, name=a.id, line_shape="hv", line_color=a.color, line_dash="dot")
    if k.get("wip_mean") is not None:
        fig.add_hline(y=k["wip_mean"], line_dash="dash", line_color="#888",
                      annotation_text=f"mean {k['wip_mean']:.1f}", annotation_position="top left")
    fig.update_layout(title="WIP over time (parts)", xaxis_title="min", **{**LAYOUT, "height": 280},
                      legend=dict(orientation="h", y=-0.25))
    return fig
