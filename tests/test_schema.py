import pytest

from factsimod.scenario.models import Scenario


def test_toy_scenario_loads():
    sc = Scenario.load("scenarios/toy_line.json")
    assert len(sc.machines) == 5


def test_bad_reference_rejected():
    sc = Scenario.load("scenarios/toy_line.json").model_dump()
    sc["machines"][0]["type"] = "NOPE"
    with pytest.raises(ValueError):
        Scenario.model_validate(sc)


def test_save_load_roundtrip(tmp_path):
    sc = Scenario.load("scenarios/toy_line.json")
    p = tmp_path / "s.json"
    sc.save(p)
    assert Scenario.load(p) == sc
