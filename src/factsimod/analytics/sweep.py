"""Experiment tool: run a scenario over a parameter grid with replications, check acceptance
criteria and pick the cheapest combination that meets them.

    factsimod-sweep <scenario.json|.xlsx> <sweep.json|.yaml> [--reps N] [--jobs J] [--out DIR] [--csv]

Sweep file (JSON, or YAML when PyYAML is installed):

    {"grid": {"movers.FL.count": [1, 2, 3], "movers.PT.count": "0..4", "workers.DRV.count": [1, 2]},
     "reps": 10,
     "criteria": ["machine_blocked.* == 0", "transport.tasks.*.wait_p95 < 30"],
     "cost": {"movers.FL.count": 100, "movers.PT.count": 30, "workers.DRV.count": 50},
     "kpis": ["throughput", "transport.total_min"]}

- grid: dotted paths into the scenario. In a list, a segment picks the element by `id` (a supply by `item` or
  `item@machine`), by index, or `*` = every element. "a..b" = whole numbers a to b. A `count` of 0 removes a
  mover / worker pool (and its shares in transport rules).
- criteria: "<kpi path> <op> <number>", op one of == != < <= > >=. KPI paths are the keys of `kpis()` joined
  by dots (`machine_blocked.M1`, `amounts.output.kg`); `*` / `?` match any key; every matched KPI must pass.
  They are checked on the mean over the replications.
- cost: unit cost per grid parameter (default 1): cost = sum of value x unit cost. The best combination is the
  cheapest one that meets every criterion (ties: higher throughput).
Every combination runs the same seeds (seed, seed + 1, ...), so differences come from the parameters.
Outputs in --out: sweep.xlsx (Decision, Runs, KPIs, Spec), sweep_chart.html, decision.csv with --csv.
"""
from __future__ import annotations

import argparse
import fnmatch
import itertools
import json
import math
import operator
import os
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

from factsimod.analytics.kpi import _t95, kpis
from factsimod.engine.core import simulate
from factsimod.scenario.models import Scenario

OPS = {"==": operator.eq, "!=": operator.ne, "<=": operator.le, ">=": operator.ge, "<": operator.lt, ">": operator.gt}
_CRIT = re.compile(r"^\s*(\S+)\s*(==|!=|<=|>=|<|>)\s*(-?[0-9.eE+-]+)\s*$")
DEFAULT_KPIS = ["throughput", "throughput_per_hour", "cycle_time_mean", "wip_mean"]


# ----------------------------------------------------------------- spec
def load_spec(path: str | Path) -> dict:
    text = Path(path).read_text(encoding="utf-8")
    if str(path).endswith((".yaml", ".yml")):
        try:
            import yaml
        except ImportError as ex:  # optional: JSON always works
            raise SystemExit("YAML sweep files need PyYAML (pip install pyyaml) - or write the file as JSON") from ex
        return yaml.safe_load(text)
    return json.loads(text)


def grid_values(v) -> list:
    """[1, 2, 3] as is; "0..4" -> [0, 1, 2, 3, 4]; a single value -> [value]."""
    if isinstance(v, str) and ".." in v:
        a, b = v.split("..")
        return list(range(int(a), int(b) + 1))
    return list(v) if isinstance(v, list | tuple) else [v]


def combinations(grid: dict) -> list[dict]:
    keys = list(grid)
    return [dict(zip(keys, vals)) for vals in itertools.product(*(grid_values(grid[k]) for k in keys))]


def parse_criteria(items: list[str]) -> list[tuple[str, str, float]]:
    out = []
    for c in items or []:
        m = _CRIT.match(c)
        if not m:
            raise ValueError(f"criterion '{c}' must look like 'kpi.path <op> number' (op: == != < <= > >=)")
        out.append((m.group(1), m.group(2), float(m.group(3))))
    return out


# ----------------------------------------------------------------- scenario paths
def _pick(lst: list, seg: str) -> list[int]:
    if seg == "*":
        return list(range(len(lst)))
    if seg.isdigit():
        return [int(seg)] if int(seg) < len(lst) else []
    for i, x in enumerate(lst):
        if isinstance(x, dict) and seg in (x.get("id"), x.get("item"), f"{x.get('item')}@{x.get('machine')}"):
            return [i]
    return []


def set_path(d: dict, path: str, value) -> None:
    """Set `value` at dotted `path` in a scenario dump (in place). Raises KeyError for an unknown path."""
    segs = path.split(".")
    if len(segs) == 3 and segs[0] in ("movers", "workers") and segs[2] == "count" and value == 0:
        _remove_pool(d, segs[0], segs[1])
        return
    nodes = [d]
    for k, seg in enumerate(segs):
        last = k == len(segs) - 1
        nxt = []
        for n in nodes:
            if isinstance(n, list):
                idx = _pick(n, seg)
                if not idx:
                    ids = [x.get("id", x.get("item")) for x in n if isinstance(x, dict)]
                    raise KeyError(f"{path}: no '{seg}' (there are {ids})")
                if last:
                    for i in idx:
                        n[i] = value
                nxt += [n[i] for i in idx]
            elif isinstance(n, dict):
                if seg not in n:
                    raise KeyError(f"{path}: no field '{seg}' (fields: {sorted(n)})")
                if last:
                    n[seg] = value
                nxt.append(n[seg])
            else:
                raise KeyError(f"{path}: '{seg}' is inside a plain value")
        nodes = nxt


def _remove_pool(d: dict, kind: str, pid: str) -> None:
    """count 0: the pool is not there - drop it and (movers) its shares in the transport rules."""
    if not any(x.get("id") == pid for x in d[kind]):
        raise KeyError(f"{kind}.{pid}: no such pool")
    d[kind] = [x for x in d[kind] if x.get("id") != pid]
    if kind == "movers":
        for r in d.get("transport", []):
            r["movers"].pop(pid, None)
            if not r["movers"]:
                r["movers"] = {"SELF": 1.0}


def apply(sc: Scenario, params: dict) -> Scenario:
    d = sc.model_dump()
    for path, v in params.items():
        set_path(d, path, v)
    return Scenario.model_validate(d)


# ----------------------------------------------------------------- KPIs
def flatten(k: dict, prefix: str = "") -> dict[str, float]:
    """Nested KPI dict -> {"a.b.c": number} (numbers and booleans only)."""
    out: dict[str, float] = {}
    for key, v in k.items():
        name = f"{prefix}{key}"
        if isinstance(v, dict):
            out.update(flatten(v, name + "."))
        elif isinstance(v, bool | int | float) and not (isinstance(v, float) and math.isnan(v)):
            out[name] = float(v)
    return out


def mean_ci(values: list[float]) -> tuple[float, float]:
    s = pd.Series(values, dtype=float).dropna()
    if s.empty:
        return math.nan, math.nan
    half = _t95(len(s) - 1) * s.std() / len(s) ** 0.5 if len(s) > 1 else 0.0
    return float(s.mean()), float(half)


def check(means: dict[str, float], crit: list[tuple[str, str, float]]) -> list[tuple[bool, float | None]]:
    """Per criterion: (passed, worst value among the matched KPIs). No matching KPI = not passed."""
    res = []
    for pat, op, thr in crit:
        hit = [v for key, v in means.items() if fnmatch.fnmatchcase(key, pat) and not math.isnan(v)]
        if op in ("==", "!="):  # equality with a tolerance (shares and means are floats)
            def ok_of(v, op=op, thr=thr):
                return (abs(v - thr) < 1e-9) == (op == "==")
        else:
            def ok_of(v, f=OPS[op], thr=thr):
                return f(v, thr)
        bad = [v for v in hit if not ok_of(v)]
        pool = bad or hit
        worst = (max(pool) if op in ("<", "<=") else min(pool) if op in (">", ">=") else pool[0]) if pool else None
        res.append((bool(hit) and not bad, worst))
    return res


# ----------------------------------------------------------------- running
_BASE: Scenario | None = None


def _init(dump: str) -> None:
    global _BASE
    _BASE = Scenario.model_validate_json(dump)


def _one(task: tuple[int, dict, int]) -> tuple[int, int, dict[str, float]]:
    i, params, seed = task
    sc = apply(_BASE, params)
    return i, seed, flatten(kpis(simulate(sc, seed=seed)))


def run_sweep(sc: Scenario, spec: dict, reps: int | None = None, jobs: int | None = None, progress=None) -> dict:
    """Run every combination `reps` times; returns {"rows": decision rows, "runs": per-run rows, "kpis": long
    table of means, "best": best row or None, "criteria": parsed criteria}."""
    reps = int(reps or spec.get("reps") or sc.run.replications or 1)
    crit = parse_criteria(spec.get("criteria", []))
    grid = spec.get("grid") or {}
    if not grid:
        raise ValueError("the sweep file needs a non-empty 'grid'")
    cost = spec.get("cost") or {}
    combos = combinations(grid)
    valid, errors = [], {}
    for i, p in enumerate(combos):
        try:
            apply(sc, p)
            valid.append(i)
        except (KeyError, ValueError) as ex:
            msg = str(ex).split("Value error, ")[-1].split("[type=")[0].strip()
            if isinstance(ex, KeyError):
                raise SystemExit(f"Sweep grid: {ex.args[0]}") from ex
            errors[i] = msg
    tasks = [(i, combos[i], sc.run.seed + r) for i in valid for r in range(reps)]
    results: dict[int, list[dict]] = {i: [] for i in valid}
    runs = []
    jobs = max(1, min(jobs or os.cpu_count() or 1, len(tasks) or 1))
    done = 0
    if jobs == 1:
        _init(sc.model_dump_json())
        it = map(_one, tasks)
        pool = None
    else:
        pool = ProcessPoolExecutor(max_workers=jobs, initializer=_init, initargs=(sc.model_dump_json(),))
        it = pool.map(_one, tasks, chunksize=max(1, len(tasks) // (jobs * 8)))
    try:
        for i, seed, flat in it:
            results[i].append(flat)
            runs.append({**combos[i], "combination": i + 1, "seed": seed, **flat})
            done += 1
            if progress:
                progress(done, len(tasks))
    finally:
        if pool is not None:
            pool.shutdown()
    show = list(dict.fromkeys(DEFAULT_KPIS + list(spec.get("kpis", []))))
    rows, long = [], []
    for i, p in enumerate(combos):
        row = {**p, "cost": sum(float(v) * float(cost.get(k, 1.0)) for k, v in p.items()), "runs": len(results.get(i, []))}
        if i in errors:
            rows.append({**row, "feasible": False, "error": errors[i]})
            continue
        keys = list(dict.fromkeys(k for f in results[i] for k in f))
        stats = {k: mean_ci([f.get(k, math.nan) for f in results[i]]) for k in keys}
        means = {k: m for k, (m, _) in stats.items()}
        long += [{"combination": i + 1, **p, "kpi": k, "mean": m, "ci95": h} for k, (m, h) in stats.items()]
        res = check(means, crit)
        row["feasible"] = all(ok for ok, _ in res)
        for (pat, op, thr), (ok, worst) in zip(crit, res):
            row[f"{pat} {op} {thr:g}"] = worst
            row[f"{pat} {op} {thr:g} ok"] = ok
        for k in show:
            for key in [x for x in keys if fnmatch.fnmatchcase(x, k)] or [k]:
                m, h = stats.get(key, (math.nan, math.nan))
                row[key], row[f"{key} ±"] = m, h
        rows.append(row)
    feas = [r for r in rows if r.get("feasible")]
    best = min(feas, key=lambda r: (r["cost"], -(r.get("throughput") or 0))) if feas else None
    return {"rows": rows, "runs": runs, "kpis": long, "best": best, "criteria": crit, "reps": reps,
            "grid": {k: grid_values(v) for k, v in grid.items()}}


# ----------------------------------------------------------------- output
def write_outputs(out: dict, spec: dict, folder: str | Path, csv: bool = False) -> list[Path]:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    dec = pd.DataFrame(out["rows"])
    if out["best"] is not None:
        dec.insert(0, "best", [r is out["best"] for r in out["rows"]])
    files = [folder / "sweep.xlsx", folder / "sweep_chart.html"]
    with pd.ExcelWriter(files[0]) as xw:
        dec.to_excel(xw, sheet_name="Decision", index=False)
        pd.DataFrame(out["runs"]).to_excel(xw, sheet_name="Runs", index=False)
        pd.DataFrame(out["kpis"]).to_excel(xw, sheet_name="KPIs", index=False)
        pd.DataFrame([{"key": k, "value": json.dumps(v)} for k, v in {**spec, "reps": out["reps"]}.items()]
                     ).to_excel(xw, sheet_name="Spec", index=False)
    chart(out).write_html(files[1], include_plotlyjs="cdn")
    if csv:
        files.append(folder / "decision.csv")
        dec.to_csv(files[-1], index=False)
    return files


def chart(out: dict):
    """Cost against throughput (mean ± 95 % CI) per combination; feasible ones green, the best one starred."""
    import plotly.graph_objects as go

    fig = go.Figure()
    params = list(out["grid"])
    for feas, color, name in ((True, "#2e7d32", "meets the criteria"), (False, "#c62828", "fails")):
        rs = [r for r in out["rows"] if bool(r.get("feasible")) == feas and "throughput" in r]
        if not rs:
            continue
        fig.add_trace(go.Scatter(
            x=[r["cost"] for r in rs], y=[r["throughput"] for r in rs], mode="markers", name=name,
            marker={"color": color, "size": 9},
            error_y={"type": "data", "array": [r.get("throughput ±", 0) for r in rs], "visible": True},
            text=["<br>".join(f"{p} = {r[p]}" for p in params) for r in rs], hovertemplate="%{text}<extra></extra>"))
    b = out["best"]
    if b is not None and "throughput" in b:
        fig.add_trace(go.Scatter(x=[b["cost"]], y=[b["throughput"]], mode="markers", name="best",
                                 marker={"symbol": "star", "size": 18, "color": "#f9a825",
                                         "line": {"color": "#333", "width": 1}}))
    fig.update_layout(title="Sweep: cost vs throughput", xaxis_title="cost", yaxis_title="throughput (mean)",
                      template="plotly_white")
    return fig


def _load_scenario(path: str) -> Scenario:
    if path.endswith(".xlsx"):
        from factsimod.scenario.excel_io import import_excel
        return import_excel(path, base=Scenario())
    return Scenario.load(path)


def main() -> None:
    ap = argparse.ArgumentParser(description="Parameter sweep with replications and acceptance criteria")
    ap.add_argument("scenario")
    ap.add_argument("sweep")
    ap.add_argument("--reps", type=int, default=None, help="replications per combination (default: sweep file)")
    ap.add_argument("--jobs", type=int, default=None, help="parallel processes (default: all cores)")
    ap.add_argument("--out", default="outputs/sweep")
    ap.add_argument("--csv", action="store_true", help="also write decision.csv")
    a = ap.parse_args()
    sc, spec = _load_scenario(a.scenario), load_spec(a.sweep)
    n = len(combinations(spec.get("grid") or {}))
    print(f"{n} combinations x {a.reps or spec.get('reps') or sc.run.replications or 1} replications")

    def tick(done: int, total: int) -> None:
        if done == total or done % max(1, total // 20) == 0:
            print(f"  {done}/{total} runs", flush=True)

    out = run_sweep(sc, spec, a.reps, a.jobs, tick)
    files = write_outputs(out, spec, a.out, a.csv)
    b = out["best"]
    if b is None:
        print("No combination meets every criterion.")
    else:
        print("Best (cheapest meeting every criterion): " + ", ".join(f"{k} = {b[k]}" for k in out["grid"])
              + f"  (cost {b['cost']:g}, throughput {b.get('throughput', math.nan):.1f})")
    for f in files:
        print(f"wrote {f}")


if __name__ == "__main__":
    main()
