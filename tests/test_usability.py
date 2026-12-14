"""Usability and data entry: plain-word schema errors, run-setting checks, capacity pre-check,
duplicating products, distribution texts for tables, Excel import with all errors, templates, autosave."""
import openpyxl
import pytest

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.layout.validate import _load_warnings, schema_issues, validate_layout
from factsimod.scenario.edit import duplicate_product
from factsimod.scenario.excel_io import ExcelFormatError, import_excel, write_template
from factsimod.scenario.models import Dist, RunSettings, Scenario
from factsimod.ui import files
from factsimod.ui.panels import dist_from_text, dist_text, unit_of


def _bad_blank():
    sc = files.blank_scenario()
    d = sc.arrivals[0].interarrival
    d.kind, d.a, d.b = "uniform", 5.0, 1.0  # what a field write without a check would leave behind
    sc.machines[0].pm_every, sc.machines[0].pm_time = 10.0, 20.0
    return sc


# ------------------------------------------------------------------ errors in plain words
def test_schema_issues_name_the_object_and_field():
    issues = schema_issues(_bad_blank())
    texts = [str(i) for i in issues]
    assert "Arrival stream 1 (A) › Time between arrivals: uniform: high (1.0) < low (5.0)" in texts
    assert any(t.startswith("Machine M-1: planned maintenance") for t in texts)  # no 'Machine M-1' twice
    refs = {i.ref for i in issues}
    assert ("source", 0) in refs and ("machine", "M-1") in refs
    assert all(i.level == "error" for i in issues)
    assert not any("pydantic" in t or "type=" in t for t in texts)


def test_model_check_reports_value_errors_first():
    assert [str(i) for i in validate_layout(_bad_blank())] == [str(i) for i in schema_issues(_bad_blank())]
    assert schema_issues(files.blank_scenario()) == []


def test_run_settings_are_checked():
    with pytest.raises(ValueError, match="horizon"):
        RunSettings(horizon=-5)
    with pytest.raises(ValueError, match="warm-up"):
        RunSettings(horizon=100, warmup=100)
    sc = files.blank_scenario()
    sc.run.warmup = 600  # longer than the 480 min horizon
    assert [str(i) for i in schema_issues(sc)] == ["Run settings: warm-up must be >= 0 and shorter than the horizon"]


# ------------------------------------------------------------------ capacity pre-check
def test_capacity_precheck():
    sc = Scenario.load("scenarios/toy_line.json")
    assert _load_warnings(sc) == []
    for a in sc.arrivals:
        a.interarrival = Dist(kind="exp", a=a.interarrival.mean() / 3)
    w = _load_warnings(sc)
    assert len(w) == 3 and all("pile up" in str(x) and x.ref[0] == "machine" for x in w)
    for a in sc.arrivals:
        a.quantity = 10  # streams with a quantity (orders) are left out
    assert _load_warnings(sc) == []


# ------------------------------------------------------------------ duplicate
def test_duplicate_product_copies_routing_times_arrivals():
    sc = Scenario.load("scenarios/toy_line.json")
    pid = sc.products[0].id
    m = next(m for m in sc.machines if m.type == sc.products[0].routing[0].machine_type)
    m.process_time[pid] = Dist(kind="const", a=2.5)
    sc.arrivals[0].order, sc.arrivals[0].quantity = "O1", 5
    new = duplicate_product(sc, pid)
    sc = Scenario.model_validate(sc.model_dump())
    src, cp = (next(p for p in sc.products if p.id == x) for x in (pid, new))
    assert new != pid and cp.routing == src.routing
    assert m.process_time[new] == m.process_time[pid]
    copies = [a for a in sc.arrivals if a.product == new]
    assert copies and all(a.order is None and a.due is None for a in copies)


# ------------------------------------------------------------------ distribution texts and units
@pytest.mark.parametrize("d", [Dist(kind="const", a=4), Dist(kind="uniform", a=0.25, b=0.5),
                               Dist(kind="tri", a=3, b=4, c=6), Dist(kind="exp", a=120),
                               Dist(kind="normal", a=4, b=1), Dist(kind="lognormal", a=4, b=1.5)])
def test_dist_text_round_trip(d):
    assert dist_from_text(dist_text(d)) == d


def test_dist_from_text_forms_and_errors():
    assert dist_from_text("30 s") == Dist(kind="const", a=0.5)
    assert dist_from_text("2 h") == Dist(kind="const", a=120)
    assert dist_from_text("3 - 5") == Dist(kind="uniform", a=3, b=5)
    assert dist_from_text("4 +- 1") == Dist(kind="normal", a=4, b=1)
    assert dist_from_text("2.5 m/min", rate=True) == Dist(kind="const", a=2.5)
    for bad, why in (("5 - 1", "high"), ("x", "not a number"), ("-3", "≥ 0")):
        with pytest.raises(ValueError, match=why):
            dist_from_text(bad)


def test_unit_of():
    assert unit_of(0.5) == "s" and unit_of(4) == "min" and unit_of(480) == "h" and unit_of(90) == "min"
    assert unit_of(4320, {"min": 1, "h": 60, "d": 1440}) == "d"


# ------------------------------------------------------------------ Excel: all row problems at once
def test_excel_import_lists_all_problems(tmp_path):
    p = tmp_path / "t.xlsx"
    write_template(p)
    wb = openpyxl.load_workbook(p)
    ws = wb["Machines"]
    hdr = [c.value for c in ws[1]]
    ws.cell(2, hdr.index("x") + 1).value = None
    wa = wb["Arrivals"]
    h2 = [c.value for c in wa[1]]
    wa.cell(2, h2.index("due") + 1).value = 50
    wb.save(p)
    with pytest.raises(ExcelFormatError) as ex:
        import_excel(p)
    msg = str(ex.value)
    assert msg.startswith("2 problem(s)") and "Machines' row 2" in msg and "Arrivals' row 2" in msg


# ------------------------------------------------------------------ templates, autosave files
@pytest.mark.parametrize("key", list(files.TEMPLATES))
def test_templates_are_valid_and_run(key):
    sc = files.TEMPLATES[key][1]()
    assert validate_layout(sc) == []
    assert kpis(simulate(sc))["throughput"] > 0


def test_autosave_file_is_hidden(tmp_path):
    (tmp_path / "line.json").write_text(files.blank_scenario().model_dump_json())
    auto = files.autosave_path(tmp_path, tmp_path / "line.json")
    auto.write_text("{}")
    assert auto.name == ".line.autosave.json"
    assert files.autosave_path(tmp_path, None).name == ".untitled.autosave.json"
    assert [r["name"] for r in files.list_scenarios(tmp_path)] == ["line.json"]
