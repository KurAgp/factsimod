import pandas as pd
import pytest

from factsimod.engine.core import simulate
from factsimod.scenario.excel_io import (
    FORMAT,
    ExcelFormatError,
    export_excel,
    import_excel,
    template_scenario,
    write_template,
)
from factsimod.scenario.models import Scenario


def test_excel_roundtrip_runs(tmp_path):
    sc = Scenario.load("scenarios/toy_line.json")
    p = tmp_path / "toy.xlsx"
    export_excel(sc, p)
    sc2 = import_excel(p, base=sc)
    assert sc2.model_dump() == sc.model_dump()
    assert len(simulate(sc2).log) > 0


def test_roundtrip_with_areas_belts_and_product_times(tmp_path):
    sc = Scenario.load("scenarios/wip_conveyor_line.json")
    sc.machines[0].process_time["B"] = sc.machines[0].default_time.model_copy(update={"a": 1.0})
    p = tmp_path / "demo.xlsx"
    export_excel(sc, p)
    assert import_excel(p, base=Scenario()).model_dump(exclude={"name", "buffers"}) == sc.model_dump(exclude={"name", "buffers"})


def test_template_has_guide_and_every_sheet(tmp_path):
    p = tmp_path / "t.xlsx"
    write_template(p)
    x = pd.read_excel(p, sheet_name=None)
    assert "Guide" in x and set(FORMAT) <= set(x)
    for sheet, (_, _, cols) in FORMAT.items():
        assert list(x[sheet].columns) == [c.name for c in cols]
    sc = import_excel(p)
    assert sc.model_dump(exclude={"name"}) == template_scenario().model_dump(exclude={"name"})
    assert simulate(sc).log.events


def test_optional_sheets_fall_back_to_base(tmp_path):
    base = Scenario.load("scenarios/wip_conveyor_line.json")
    p = tmp_path / "min.xlsx"
    export_excel(base, p)
    x = pd.read_excel(p, sheet_name=None)
    with pd.ExcelWriter(p) as xw:  # keep only the required sheets
        for s, (req, _, _) in FORMAT.items():
            if req:
                x[s].to_excel(xw, sheet_name=s, index=False)
    sc = import_excel(p, base=base)
    assert sc.layout == base.layout and sc.run == base.run and sc.workers == base.workers


@pytest.mark.parametrize("sheet,col,value,msg", [
    ("Machines", "time_kind", "gauss", "Sheet 'Machines' row 2: time_kind 'gauss'"),
    ("Machines", "type", "LASER", "unknown type LASER"),
    ("Machines", "x", None, "Sheet 'Machines' row 2: column 'x' is empty"),
    ("Arrivals", "iat_b", None, None),  # exp needs no b -> fine
    ("Machines", "time_c", 1.0, "Sheet 'Machines' row 2: "),  # tri with high < mode
])
def test_import_errors_name_sheet_row_and_column(tmp_path, sheet, col, value, msg):
    sc = Scenario.load("scenarios/toy_line.json")
    p = tmp_path / "bad.xlsx"
    export_excel(sc, p)
    x = pd.read_excel(p, sheet_name=None)
    x[sheet].loc[0, col] = value
    with pd.ExcelWriter(p) as xw:
        for s, df in x.items():
            df.to_excel(xw, sheet_name=s, index=False)
    if msg is None:
        import_excel(p, base=sc)
        return
    with pytest.raises(ExcelFormatError, match=msg.replace("(", r"\(")):
        import_excel(p, base=sc)


def test_missing_required_sheet(tmp_path):
    p = tmp_path / "x.xlsx"
    pd.DataFrame({"a": [1]}).to_excel(p, sheet_name="Foo", index=False)
    with pytest.raises(ExcelFormatError, match="Missing sheet 'MachineTypes'"):
        import_excel(p)
