"""Generator machines (no input, output places, blocking, campaigns, changeovers)."""
import itertools

import pandas as pd
import pytest

from factsimod.analytics.kpi import kpis
from factsimod.engine.core import simulate
from factsimod.layout.validate import validate_layout
from factsimod.scenario.excel_io import export_excel, import_excel
from factsimod.scenario.models import (
    Arrival,
    CampaignItem,
    Dist,
    Machine,
    MachineType,
    MoverPool,
    Operation,
    Product,
    RunSettings,
    Scenario,
    TransportRule,
    WipArea,
)
from factsimod.ui.replay import Replay

DAY = 1440.0


def _gens(n=3, fill=40.0, slots=None, horizon=7 * DAY, campaign=None, setup=None, offset=0.0, prods=("A",),
          forklift_speed=None, mtbf=None) -> Scenario:
    """n generators of type GEN in a row; products go straight to the sink (or by a slow forklift)."""
    ms = [Machine(id=f"G{k + 1}", type="GEN", x=5 + 6 * k, y=10, generator=True, output_slots=slots,
                  default_time=Dist(kind="const", a=fill), campaign=campaign or [], setup_time=setup,
                  start_offset=offset * k, mtbf=mtbf, mttr=Dist(kind="exp", a=60) if mtbf else None)
          for k in range(n)]
    sc = Scenario(machine_types=[MachineType(id="GEN", w=3, h=2)], machines=ms,
                  products=[Product(id=p, routing=[Operation(machine_type="GEN")]) for p in prods],
                  run=RunSettings(horizon=horizon, sink_x=20, sink_y=3))
    if forklift_speed:
        sc.movers = [MoverPool(id="FL", kind="forklift", count=1, speed=forklift_speed, home_x=20, home_y=3)]
        sc.transport = [TransportRule(start="GEN", end="SINK", movers={"FL": 1.0}, handling=4.0)]
    return sc


def _ev(df, event, **kw):
    out = df[df.event == event]
    for k, v in kw.items():
        out = out[out[k] == v]
    return out


def test_defaults_keep_machines_normal():
    m = Machine(id="M", type="T", x=0, y=0)
    assert (m.generator, m.output_slots, m.campaign, m.start_offset) == (False, None, [], 0.0)
    k = kpis(simulate(Scenario.load("scenarios/toy_line.json")))
    assert k["generators"] == {} and "generated" not in k


def test_three_generators_fill_756_parts_in_7_days_without_blocking():
    res = simulate(_gens())
    k = kpis(res)
    assert k["generated"] == 3 * 252 == 756  # 10080 / 40 = 252 fills each, the last one ends at the horizon
    for g in k["generators"].values():
        assert g["made"] == 252 and g["blocked_n"] == 0 and g["blocked_min"] == 0.0
    df = res.log.to_frame()
    assert _ev(df, "blocked").empty and _ev(df, "queue").empty  # nobody queues at a generator
    assert set(_ev(df, "arrive")["loc"]) == {"G1", "G2", "G3"}  # parts are born at the generators


def _on_output_max(df, gen):
    """Most pallets on a generator's output places at once (arrive = placed to fill, pickup = gone)."""
    ev = df[(df["loc"] == gen) & df.event.isin(["arrive", "pickup"])].sort_values("t", kind="stable")
    n = mx = 0
    for r in ev.itertuples():
        n += 1 if r.event == "arrive" else -1
        mx = max(mx, n)
    return mx


@pytest.mark.parametrize("slots", [1, 2])
def test_few_output_places_and_a_slow_forklift_block_the_generators(slots):
    res = simulate(_gens(slots=slots, forklift_speed=1.0))
    k = kpis(res)
    df = res.log.to_frame()
    total_blocked = sum(g["blocked_min"] for g in k["generators"].values())
    assert total_blocked > 0
    for gid, g in k["generators"].items():
        assert _on_output_max(df, gid) <= slots  # never more pallets than places
        assert g["pickup_mean"] > 0 and g["pickup_max"] >= max(g["pickup_p95"], g["pickup_mean"])
        assert k["machine_blocked"][gid] == pytest.approx(g["blocked_share"])
        b = _ev(df, "blocked", entity=gid)
        assert (b["attrs"].apply(lambda a: a["reason"]) == "output_full").all()
        picks = _ev(df, "pickup", loc=gid).t
        assert all((picks - (t + d)).abs().min() < 1e-6 for t, d in zip(b.t, b.dur))  # a block ends with a pickup
    if slots == 1:
        assert all(g["blocked_n"] > 0 for g in k["generators"].values())
        more = kpis(simulate(_gens(slots=3, forklift_speed=1.0)))
        assert sum(g["blocked_min"] for g in more["generators"].values()) < total_blocked


def test_campaign_2_days_A_1_day_B_runs_in_order_with_changeovers():
    plan = [CampaignItem(product="A", duration=2 * DAY), CampaignItem(product="B", duration=1 * DAY)]
    res = simulate(_gens(n=1, campaign=plan, setup=Dist(kind="const", a=30), horizon=10 * DAY, prods=("A", "B")))
    df = res.log.to_frame()
    fills = _ev(df, "start", entity="G1")
    prod = fills["attrs"].apply(lambda a: a["product"])

    def planned(t):
        return "A" if t % (3 * DAY) < 2 * DAY else "B"

    assert all(p == planned(t) for t, p in zip(fills.t, prod))  # every fill follows the plan clock
    runs = [p for i, p in enumerate(prod) if i == 0 or p != prod.iloc[i - 1]]
    assert runs == ["A", "B", "A", "B", "A", "B", "A"]
    co = _ev(df, "changeover", entity="G1")
    assert [(a["from"], a["to"]) for a in co["attrs"]] == list(itertools.pairwise(runs))
    assert (co.dur == 30).all()
    bounds = [2 * DAY, 3 * DAY, 5 * DAY, 6 * DAY, 8 * DAY, 9 * DAY]
    for t, b in zip(co.t, bounds):  # starts with the first fill at / after the boundary (a running fill ends first)
        assert b <= t < b + 40
    after = [fills.t[fills.t > t].min() for t in co.t]
    assert after == pytest.approx([t + 30 for t in co.t])
    k = kpis(res)
    g = k["generators"]["G1"]
    assert g["changeovers"] == 6 and g["changeover_min"] == 180
    assert g["made_by_product"]["A"] > g["made_by_product"]["B"] > 0


def test_count_campaign_and_start_offset():
    plan = [CampaignItem(product="A", count=5), CampaignItem(product="B", count=3)]
    df = simulate(_gens(n=1, fill=10, campaign=plan, setup=Dist(kind="const", a=5), horizon=300,
                        prods=("A", "B"))).log.to_frame()
    seq = "".join(a["product"] for a in _ev(df, "start", entity="G1")["attrs"])
    assert seq.startswith("AAAAABBBAAAAABBBAAAAA")
    plan = [CampaignItem(product="A", duration=100), CampaignItem(product="B", duration=100)]
    df = simulate(_gens(n=2, fill=10, campaign=plan, offset=50, horizon=600, prods=("A", "B"))).log.to_frame()
    first_b = {}
    for r in _ev(df, "start", etype="machine").itertuples():
        if r.attrs["product"] == "B":
            first_b.setdefault(r.entity, r.t)
    assert first_b == {"G1": 100, "G2": 150}  # G2's plan starts 50 min later: its first item runs longer
    assert _ev(df, "changeover").empty  # no changeover time given: the product switches at once


def test_breakdowns_on_generators_and_same_seed_same_log():
    sc = _gens(n=2, slots=2, forklift_speed=20, mtbf=Dist(kind="exp", a=600), horizon=3 * DAY)
    a, b = simulate(sc, seed=5).log.to_frame(), simulate(sc, seed=5).log.to_frame()
    pd.testing.assert_frame_equal(a, b)
    assert not simulate(sc, seed=6).log.to_frame().equals(a)
    down = _ev(a, "down")
    assert len(down)
    for r in down.itertuples():  # no fill runs while the generator is down (non-preemptive, as other machines)
        f = _ev(a, "start", entity=r.entity)
        assert not ((f.t < r.t + r.dur - 1e-9) & (f.t + f.dur > r.t + 1e-9)).any()


def test_generator_feeds_a_slower_machine_and_blocks():
    sc = _gens(n=1, fill=10, slots=2, horizon=2000)
    sc.machine_types.append(MachineType(id="CUT"))
    sc.machines.append(Machine(id="C1", type="CUT", x=14, y=4, default_time=Dist(kind="const", a=15), queue_capacity=1))
    sc.products[0].routing.append(Operation(machine_type="CUT"))
    res = simulate(sc)
    k = kpis(res)
    g = k["generators"]["G1"]
    assert g["blocked_share"] > 0.2 and g["pickup_mean"] > 5  # the full pallets wait for room at C1
    assert k["machine_utilisation"]["C1"] > 0.95
    assert abs(k["throughput"] - 2000 / 15) <= 3
    legs = k["transport"]["legs"]
    assert legs["G1>C1"]["wait_mover_mean"] == pytest.approx(g["pickup_mean"], rel=1e-6)


def test_validation_rules():
    sc = _gens(n=1)
    with pytest.raises(ValueError, match="generator machine and takes no input"):
        Scenario.model_validate({**sc.model_dump(), "layout": {**sc.layout.model_dump(), "wip_areas": [
            WipArea(id="W", x=1, y=1, machines=["G1"]).model_dump()]}})
    bad = sc.model_dump()
    bad["products"][0]["routing"].append({"machine_type": "GEN"})
    with pytest.raises(ValueError, match="step 2 goes to type GEN"):
        Scenario.model_validate(bad)
    with pytest.raises(ValueError, match="exactly one product"):
        _gens(n=1, prods=("A", "B"))
    with pytest.raises(ValueError, match="both a duration and a count"):
        Machine(id="G", type="GEN", x=0, y=0, campaign=[CampaignItem(product="A", duration=1, count=1)])
    with pytest.raises(ValueError, match="only the last item"):
        Machine(id="G", type="GEN", x=0, y=0, campaign=[CampaignItem(product="A"), CampaignItem(product="B", count=2)])
    bad = _gens(n=1).model_dump()
    bad["machine_types"].append({"id": "CUT"})
    bad["machines"].append({"id": "C1", "type": "CUT", "x": 14, "y": 4})
    bad["products"].append({"id": "X", "routing": [{"machine_type": "CUT"}]})
    bad["machines"][0]["campaign"] = [{"product": "X"}]
    with pytest.raises(ValueError, match="routing starts on type GEN"):
        Scenario.model_validate(bad)
    sc = _gens(n=1, horizon=600)
    sc.arrivals = [Arrival(product="A", interarrival=Dist(kind="const", a=5))]
    assert any("Arrival of A is ignored" in w for w in validate_layout(sc))
    df = simulate(sc).log.to_frame()
    assert (_ev(df, "arrive")["loc"] == "G1").all()  # the arrival made nothing
    sc = _gens(n=1, slots=50)
    assert any("output place" in w for w in validate_layout(sc))  # 50 places run off the 40 m floor


def test_excel_round_trip_with_campaigns(tmp_path):
    plan = [CampaignItem(product="A", duration=2 * DAY), CampaignItem(product="B", count=12)]
    sc = _gens(n=2, slots=3, campaign=plan, setup=Dist(kind="uniform", a=20, b=40), offset=240, prods=("A", "B"))
    p = tmp_path / "gen.xlsx"
    export_excel(sc, p)
    back = import_excel(p, base=Scenario())
    assert back.model_dump(exclude={"name", "layout"}) == sc.model_dump(exclude={"name", "layout"})
    assert back.machines[1].start_offset == 240 and back.machines[0].campaign == plan


def test_replay_shows_filling_full_changeover_and_blocked():
    plan = [CampaignItem(product="A", duration=600), CampaignItem(product="B", duration=600)]
    sc = _gens(n=1, slots=1, forklift_speed=3.0, campaign=plan, setup=Dist(kind="const", a=30), horizon=1500,
               prods=("A", "B"))
    res = simulate(sc)
    rp = Replay(res)
    df = res.log.to_frame()
    pid = _ev(df, "arrive").entity.iloc[0]
    t0 = _ev(df, "start", entity=pid).t.iloc[0]
    t_full = _ev(df, "finish", entity=pid).t.iloc[0]
    t_go = _ev(df, "move", entity=pid).t.iloc[0]
    assert rp.output_state(pid, t0 + 1) == "filling" and rp.output_state(pid, (t_full + t_go) / 2) == "full"
    assert rp.output_state(pid, t_go + 1) is None and rp.output_count("G1", t0 + 1) == 1
    co = _ev(df, "changeover").iloc[0]
    assert rp.machine_state("G1", co.t + 1) == "changeover" and rp.gen_product("G1", co.t + co.dur + 1) == "B"
    bl = _ev(df, "blocked").iloc[0]
    assert rp.machine_state("G1", bl.t + bl.dur / 2) == "blocked"
    assert all(rp.queue_len("G1", t) == 0 for t in range(0, 1500, 37))
