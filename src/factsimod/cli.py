"""Headless runner: factsimod-run scenarios/toy_line.json [--out outputs/]"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.scenario.models import Scenario


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario")
    ap.add_argument("--out", default="outputs")
    ap.add_argument("--reps", type=int, default=None)
    a = ap.parse_args()
    sc = Scenario.load(a.scenario)
    reps = a.reps or sc.run.replications
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for r in range(reps):
        res = simulate(sc, seed=sc.run.seed + r)
        k = kpis(res)
        results.append(k)
        if r == 0:
            res.log.to_frame().to_csv(out / "eventlog.csv", index=False)
    (out / "kpis.json").write_text(json.dumps(results, indent=2))
    print(json.dumps(results[0], indent=2))


if __name__ == "__main__":
    main()
