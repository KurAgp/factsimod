"""Analytical validation: M/M/1 with lambda=1, mu=1/0.8 -> rho=0.8.
Theory: Wq = rho/(mu-lambda) = 0.8/0.25 = 3.2 min; utilisation = 0.8."""
from factsimod.analytics.kpi import kpis, waiting_times
from factsimod.engine.core import simulate
from factsimod.scenario.models import Scenario


def test_mm1_matches_theory():
    sc = Scenario.load("scenarios/mm1_benchmark.json")
    res = simulate(sc)
    wq = waiting_times(res).mean()
    util = kpis(res)["machine_utilisation"]["S1"]
    assert abs(util - 0.8) / 0.8 < 0.02
    assert abs(wq - 3.2) / 3.2 < 0.05  # single long run; tighten with replications


def test_deterministic_with_seed():
    sc = Scenario.load("scenarios/toy_line.json")
    a, b = kpis(simulate(sc, seed=7)), kpis(simulate(sc, seed=7))
    assert a == b
