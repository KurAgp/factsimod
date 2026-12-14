"""Editor support: rotation geometry, clickable warnings, undo history, safe files, scenario edits,
progress / cancel of a run."""
import pytest

from factsimod.analytics.kpi import kpis, replicate, summarize_runs
from factsimod.engine.core import Cancelled, simulate
from factsimod.layout.geometry import footprint, front, machine_rect, snap_rotation
from factsimod.layout.paths import PathService
from factsimod.layout.validate import Issue, validate_layout
from factsimod.scenario import edit
from factsimod.scenario.models import Scenario
from factsimod.ui import files
from factsimod.ui.history import History


# ------------------------------------------------------------------ rotation
def test_rotation_turns_footprint_and_access_side():
    sc = Scenario.load("scenarios/toy_line.json")
    m = sc.machines[0]
    t = sc.machine_type(m.type)
    m.x, m.y = 10.0, 10.0
    a0 = PathService(sc).access_point(m.id)
    assert a0 == pytest.approx((10.0, 10.0 - t.h / 2 - sc.layout.cell))  # rotation 0: front faces -y
    m.rotation = 90
    assert footprint(t, m) == pytest.approx((t.h, t.w))
    assert front(m) == pytest.approx((1.0, 0.0))  # 90°: front faces +x
    a90 = PathService(sc).access_point(m.id)
    assert a90 == pytest.approx((10.0 + t.h / 2 + sc.layout.cell, 10.0))
    x0, y0, x1, y1 = machine_rect(sc, m)
    assert (x1 - x0, y1 - y0) == pytest.approx((t.h, t.w))
    m.rotation = 180
    assert PathService(sc).access_point(m.id)[1] > m.y  # front faces +y
    assert [snap_rotation(d) for d in (0, 44, 46, 90, 269, 360, -90)] == [0, 0, 90, 90, 270, 0, 270]


def test_rotated_machine_blocks_its_turned_footprint():
    sc = Scenario.load("scenarios/toy_line.json")
    m = sc.machines[0]
    t = sc.machine_type(m.type)
    assert t.w != t.h
    m.x, m.y, m.rotation = 10.0, 10.0, 90
    ps = PathService(sc)
    # a point inside the turned box but outside the unturned one is blocked (and vice versa)
    long_half, short_half = max(t.w, t.h) / 2, min(t.w, t.h) / 2
    inside_turned = (10.0, 10.0 + (long_half + short_half) / 2) if t.w > t.h else (10.0 + (long_half + short_half) / 2, 10.0)
    assert not ps.is_free(*inside_turned)


def test_rotation_keeps_simulation_working():
    sc = Scenario.load("scenarios/toy_line.json")
    for m in sc.machines:
        m.rotation = 90
    k = kpis(simulate(sc))
    assert k["throughput"] > 0


# ------------------------------------------------------------------ clickable warnings
def test_issues_carry_a_reference_and_stay_strings():
    sc = Scenario.load("scenarios/toy_line.json")
    sc.machines[1].x, sc.machines[1].y = sc.machines[0].x, sc.machines[0].y
    sc.run.sink_x = -3
    w = validate_layout(sc)
    ov = next(x for x in w if "overlaps" in x)
    assert isinstance(ov, str) and isinstance(ov, Issue) and ov.ref == ("machine", sc.machines[0].id)
    sink = next(x for x in w if "sink" in x.lower())
    assert sink.ref == ("sink", "")
    assert Issue("plain").ref is None and "pla" in Issue("plain")


# ------------------------------------------------------------------ undo history
def test_history_undo_redo_and_branching():
    h = History("A")
    assert not h.can_undo
    h.commit("B")
    h.commit("B")  # unchanged: no new step
    h.commit("C")
    assert h.undo("C") == "B" and h.undo("B") == "A" and h.undo("A") is None
    assert h.redo("A") == "B" and h.can_redo
    # an uncommitted edit made after an undo is kept and clears the redo branch
    assert h.redo("B-edited") is None and not h.can_redo
    assert h.undo("B-edited") == "B"


def test_history_limit():
    h = History("0", limit=5)
    for i in range(1, 20):
        h.commit(str(i))
    assert len(h.undo_stack) == 5


# ------------------------------------------------------------------ files
def test_file_names_are_kept_inside_the_folder(tmp_path):
    (tmp_path / "line.json").write_text("{}")
    assert files.resolve(tmp_path, "line.json") == (tmp_path / "line.json").resolve()
    assert files.resolve(tmp_path, "line") == (tmp_path / "line.json").resolve()
    for bad in ("../line.json", "/etc/passwd", "a/b.json", "..", "", "missing.json", "x\\y.json"):
        assert files.resolve(tmp_path, bad) is None
    assert files.clean_name("my line 2") == "my line 2.json"
    assert files.clean_name("../x") is None and files.clean_name("a/b") is None
    assert files.free_name(tmp_path, "line") == "line-2"
    assert [r["name"] for r in files.list_scenarios(tmp_path)] == ["line.json"]


def test_blank_scenario_runs():
    sc = files.blank_scenario()
    assert kpis(simulate(sc))["throughput"] > 50
    assert validate_layout(sc) == []


# ------------------------------------------------------------------ scenario edits
def test_rename_machine_updates_every_reference():
    sc = Scenario.load("scenarios/wip_conveyor_line.json")
    old = next(c.start for c in sc.layout.conveyors if c.start not in ("SOURCE", "SINK"))
    edit.rename_machine(sc, old, "NEW-1")
    Scenario.model_validate(sc.model_dump())
    assert all(old not in (c.start, c.end) for c in sc.layout.conveyors)
    assert all(old not in a.machines for a in sc.layout.wip_areas)
    assert any(m.id == "NEW-1" for m in sc.machines)


def test_rename_type_product_mover_skill():
    sc = Scenario.load("scenarios/transport_line.json")
    edit.rename_type(sc, "CUT", "CUTTER")
    edit.rename_product(sc, "A", "SHIRT")
    edit.rename_mover(sc, "FL", "FORK")
    skill = sc.workers[0].skill
    edit.rename_skill(sc, skill, "expert")
    Scenario.model_validate(sc.model_dump())  # all references still resolve
    assert {m.type for m in sc.machines} >= {"CUTTER"}
    assert any(a.product == "SHIRT" for a in sc.arrivals)
    assert any("FORK" in r.movers for r in sc.transport)
    assert any(op.skill == "expert" for p in sc.products for op in p.routing)
    assert kpis(simulate(sc))["throughput"] > 50


def test_delete_product_and_ids():
    sc = Scenario.load("scenarios/assembly_line.json")
    comp = next(iter(next(p for p in sc.products if p.assembled).components))
    edit.delete_product(sc, comp)
    assert all(a.product != comp for a in sc.arrivals)
    assert all(comp not in p.components for p in sc.products)
    assert edit.next_id("CUT-1", ["CUT-1", "CUT-2"]) == "CUT-3"
    assert edit.next_id("PACK", ["PACK"]) == "PACK-2"
    assert edit.free_id("BELT", ["BELT-1", "BELT-3"]) == "BELT-2"
    assert edit.type_usage(sc, "CUT")[0] >= 1
    f = edit.flow(Scenario.load("scenarios/assembly_line.json"), "PACK6")
    assert f[0].startswith("kit ") and f[-1] == "SINK"


# ------------------------------------------------------------------ progress / cancel
def test_progress_run_gives_identical_log_and_can_cancel():
    sc = Scenario.load("scenarios/transport_line.json")
    seen = []
    a = simulate(sc, progress=seen.append).log.to_frame()
    b = simulate(sc).log.to_frame()
    assert a.drop(columns="attrs").equals(b.drop(columns="attrs"))
    assert seen[0] == 0 and seen[-1] == 1.0 and len(seen) > 10

    def stop(f):
        if f > 0.3:
            raise Cancelled()
    with pytest.raises(Cancelled):
        simulate(sc, progress=stop)


def test_replicate_reuses_first_run_and_summarizes():
    sc = Scenario.load("scenarios/toy_line.json")
    k0 = kpis(simulate(sc))
    calls = []
    r1 = replicate(sc, 3, progress=calls.append, first=k0)
    r2 = replicate(sc, 3)
    assert calls == [0, 1 / 3, 2 / 3]
    assert r1["throughput"] == pytest.approx(r2["throughput"])
    assert summarize_runs([kpis(simulate(sc))])["throughput"][1] == 0.0
