"""Parameter sweep with replications, acceptance criteria and the cheapest feasible combination."""
import json

import pandas as pd
import pytest
from test_supplies import supply_line

from factsimod.analytics.sweep import (
    apply,
    check,
    combinations,
    flatten,
    grid_values,
    run_sweep,
    set_path,
    write_outputs,
)
from factsimod.scenario.models import MoverPool, TransportRule

SPEC = {"grid": {"movers.FL.count": [1, 2], "movers.FL.speed": [20, 80]}, "reps": 2,
        "criteria": ["supplies.*.stock_out_min < 15", "machine_blocked.* == 0"],
        "cost": {"movers.FL.count": 100, "movers.FL.speed": 1}, "kpis": ["supplies.*.deliveries"]}


def test_grid_paths_and_pool_removal():
    assert grid_values("0..3") == [0, 1, 2, 3] and grid_values(5) == [5]
    assert len(combinations({"a": [1, 2, 3], "b": "0..4", "c": [1, 2, 3]})) == 45
    sc = supply_line()
    sc.movers.append(MoverPool(id="PT", kind="pallet_truck", count=2))
    sc.transport.append(TransportRule(start="C1", end="*", movers={"PT": 1}))
    out = apply(sc, {"movers.FL.count": 3, "supplies.LABELS.unit_qty": 5, "transport.*.batch": 2,
                     "movers.PT.count": 0})
    assert out.movers[0].count == 3 and out.supplies[0].unit_qty == 5 and all(r.batch == 2 for r in out.transport)
    assert [m.id for m in out.movers] == ["FL"] and out.transport[-1].movers == {"SELF": 1.0}
    with pytest.raises(KeyError, match="no 'XX'"):
        set_path(sc.model_dump(), "movers.XX.count", 2)
    assert check({"a.x": 0.0, "a.y": 2.0}, [("a.*", "<", 3.0), ("a.*", "==", 0.0), ("b.*", ">", 0)]) == [
        (True, 2.0), (False, 2.0), (False, None)]
    assert flatten({"a": {"b": 1, "c": None, "d": [1]}, "e": True}) == {"a.b": 1.0, "e": 1.0}


@pytest.mark.parametrize("jobs", [1, 2])
def test_sweep_picks_the_cheapest_feasible_and_writes_the_table(tmp_path, jobs):
    out = run_sweep(supply_line(unit=2, reorder=0, initial=0), SPEC, jobs=jobs)
    rows = {(r["movers.FL.count"], r["movers.FL.speed"]): r for r in out["rows"]}
    assert len(rows) == 4 and all(r["runs"] == 2 for r in rows.values())
    assert not rows[(1, 20)]["feasible"] and rows[(1, 80)]["feasible"]  # a slow forklift leaves C1 short of labels
    assert out["best"] is rows[(1, 80)] and out["best"]["cost"] == 180
    assert "throughput ±" in out["best"] and "supplies.LABELS@C1.deliveries" in out["best"]
    files = write_outputs(out, SPEC, tmp_path, csv=True)
    dec = pd.read_excel(files[0], sheet_name="Decision")
    assert len(dec) == 4 and dec["best"].sum() == 1 and set(pd.ExcelFile(files[0]).sheet_names) == {
        "Decision", "Runs", "KPIs", "Spec"}
    assert len(pd.read_excel(files[0], sheet_name="Runs")) == 8 and files[1].read_text().count("plotly") > 0
    assert pd.read_csv(files[2]).shape[0] == 4


def test_cli_runs_with_a_json_spec(tmp_path, monkeypatch, capsys):
    import sys

    from factsimod.analytics import sweep
    sc_path, spec_path = tmp_path / "s.json", tmp_path / "w.json"
    supply_line(unit=2, reorder=0, initial=0).save(sc_path)
    spec_path.write_text(json.dumps({**SPEC, "grid": {"movers.FL.speed": [20, 80]}}))
    monkeypatch.setattr(sys, "argv", ["factsimod-sweep", str(sc_path), str(spec_path), "--jobs", "1", "--reps", "1",
                                      "--out", str(tmp_path / "o")])
    sweep.main()
    text = capsys.readouterr().out
    assert "2 combinations x 1 replications" in text and "movers.FL.speed = 80" in text
    assert (tmp_path / "o" / "sweep.xlsx").exists()
