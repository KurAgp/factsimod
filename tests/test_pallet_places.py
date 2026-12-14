"""WIP areas made of pallet places (size, lanes, aisles, levels)."""
import pandas as pd
import pytest

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.layout.validate import validate_layout
from factsimod.scenario.excel_io import export_excel, import_excel
from factsimod.scenario.models import Dist, Scenario, WipArea
from factsimod.ui.replay import Replay


def _stack_area(**kw) -> WipArea:
    # 10 places along x (0.7 m) x 4 lanes, 2 levels = 80 pallets, in front of PACK-1 (toy line)
    return WipArea(id="STACK", x=27.5, y=3.0, w=7.0, h=2.8, levels=2, machines=["PACK-1"], **kw)


def test_default_grid_is_the_old_0_7_m_grid():
    a = WipArea(id="A", x=1.0, y=2.0, w=4.2, h=2.1)
    cols, rows = int(a.w / 0.7), int(a.h / 0.7)
    dx, dy = a.w / cols, a.h / rows
    old = [(a.x + (i + 0.5) * dx, a.y + (j + 0.5) * dy) for j in range(rows) for i in range(cols)]
    assert [(x, y) for x, y, _ in a.slots()] == old
    assert a.size() == 18 and all(lv == 1 for _, _, lv in a.slots())


def test_10x4_places_2_levels_80_pallets_never_overlap():
    a = _stack_area()
    assert a.grid() == (4, 10) and a.size() == 80
    s = a.slots()
    assert len(s) == len(set(s)) == 80  # every (x, y, level) once
    assert len({(x, y) for x, y, _ in s}) == 40
    # fill order: bottom level first on each place, lane 1 from the entry end
    p = a.places()
    assert [(q.lane, q.pos, q.level) for q in p[:4]] == [(1, 1, 1), (1, 1, 2), (1, 2, 1), (1, 2, 2)]
    assert p[0].x < p[2].x  # entry at the low-x end


def test_simulated_pallets_never_share_a_place():
    sc = Scenario.load("scenarios/toy_line.json")
    sc.layout.wip_areas = [_stack_area()]
    sc.machines[-1].default_time = Dist(kind="const", a=20.0)  # slow packing: the area fills up
    sc.run.horizon = 2000.0
    for m in sc.machines:
        m.queue_capacity = None
    res = simulate(sc)
    df = res.log.to_frame()
    ev = df[df.event.isin(["area_in", "area_out"]) & (df["loc"] == "STACK")]
    assert ev.event.eq("area_in").sum() > 80
    held: dict[tuple, str] = {}
    peak = 0
    for r in ev.itertuples():
        key = (r.attrs["lane"], r.attrs["pos"], r.attrs["level"])
        if r.event == "area_in":
            assert key not in held, f"{r.entity} parks on {key} held by {held.get(key)}"
            if key[2] == 2:  # a top pallet always stands on a bottom one
                assert (key[0], key[1], 1) in held
            held[key] = r.entity
            peak = max(peak, len(held))
        else:
            assert held.pop(key) == r.entity
    assert peak == 80
    k = kpis(res)["wip_areas"]["STACK"]
    assert k["max"] == 80 and k["p95"] <= 80 and k["mean"] <= k["max"]
    assert k["m2"] == pytest.approx(7.0 * 2.8) and k["m2_per_pallet"] == pytest.approx(7.0 * 2.8 / 80)
    assert k["floor_places"] == 40 and set(k["level_use"]) == {1, 2}
    assert k["level_use"][1] >= k["level_use"][2] > 0
    assert 0 < k["place_use_mean"] <= k["place_use_max"] <= 1
    rp = Replay(res)
    t = float(ev[ev.event == "area_in"].t.iloc[-1])
    lv = [rp.parked_level(e, t) for e in ev.entity.unique()]
    assert 2 in lv and 1 in lv


def test_aisles_lanes_and_entry_side():
    a = WipArea(id="B", x=0, y=0, w=12.8, h=6.0, slot_w=1.25, slot_h=1.0, gap=0.05,
                lane_dir="y", aisle_every=2, aisle_w=1.0)
    lanes, deep = a.grid()
    assert (lanes, deep) == (7, 5)
    stripes = a.aisles()
    assert len(stripes) == 3
    for p in a.floor_places():  # no pallet in an aisle, none outside the area
        for sx, _, sw, _ in stripes:
            assert not (sx < p.x + a.slot_w / 2 - 1e-9 and p.x - a.slot_w / 2 + 1e-9 < sx + sw)
        assert 0 <= p.x - a.slot_w / 2 and p.x + a.slot_w / 2 <= 12.8 + 1e-9
    b = a.model_copy(update={"rotation": 180.0})
    assert b.floor_places()[0].y > a.floor_places()[0].y  # fills from the high-y end
    with pytest.raises(ValueError, match="rotation"):
        WipArea(id="C", x=0, y=0, rotation=90)


def test_capacity_above_room_is_cut_and_warned():
    sc = Scenario.load("scenarios/toy_line.json")
    sc.layout.wip_areas = [WipArea(id="W", x=27.5, y=3.0, w=1.4, h=1.4, capacity=10, machines=["PACK-1"]),
                           WipArea(id="P", x=27.5, y=6.0, w=1.0, h=1.0, slot_w=1.25, machines=["PACK-1"])]
    a = sc.layout.wip_areas[0]
    assert a.room() == 4 and a.size() == 4 and len(set(a.slots())) == 4
    w = validate_layout(sc)
    assert any("W: capacity 10 > places x levels (4)" in x for x in w)
    assert any("P: pallet 1.25 x 0.7 m is larger than the area" in x for x in w)


def test_excel_roundtrip_keeps_place_fields(tmp_path):
    sc = Scenario.load("scenarios/toy_line.json")
    sc.layout.wip_areas = [_stack_area(slot_w=0.7, gap=0.0, lane_dir="x", aisle_every=2, aisle_w=0.0, rotation=180.0)]
    p = tmp_path / "areas.xlsx"
    export_excel(sc, p)
    assert {"slot_w", "levels", "lane_dir", "aisle_every", "rotation"} <= set(pd.read_excel(p, "WipAreas").columns)
    assert import_excel(p, base=sc).layout.wip_areas == sc.layout.wip_areas
