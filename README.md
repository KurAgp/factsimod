# factsimod

2.5D digital twin of a factory floor: discrete-event simulation (SimPy), layout
editing and animated replay in the browser (NiceGUI), all in Python.

![factsimod: animated replay of a factory floor with machines, workers and a forklift](docs/factsimod.png)

## Quick start
```bash
pip install -e ".[dev]"
pytest -q                                        # 207 tests incl. M/M/1 benchmark
factsimod-run scenarios/toy_line.json --reps 5   # KPIs + outputs/eventlog.csv
factsimod-ui scenarios/toy_line.json             # open http://localhost:8080
factsimod-sweep scenarios/transport_line.json scenarios/sweeps/transport_movers.json   # grid x reps -> decision table
factsimod-template template.xlsx                 # Excel template with a worked example
```
In the UI: drag machines (snaps to a 0.5 m grid), click one to edit its time
distribution or capacity, *Run simulation*, then *Play* or scrub the slider.
Green = busy, grey = idle; people are drawn with hard hats, parts as small boxes
(colour = product). The 3D view needs a WebGL-capable browser.

## What is in the box
| Path | Content |
| --- | --- |
| `src/factsimod/scenario/` | pydantic schema (`models.py`), Excel round trip (`excel_io.py`), edit helpers (`edit.py`) |
| `src/factsimod/layout/` | walkable grid + A* distances (`paths.py`), footprints (`geometry.py`), model checks (`validate.py`) |
| `src/factsimod/engine/` | SimPy model (`core.py`), event log contract (`eventlog.py`) |
| `src/factsimod/analytics/` | KPIs from the event log (`kpi.py`), parameter sweeps (`sweep.py`) |
| `src/factsimod/ui/` | NiceGUI app (`app.py`), replay tracks (`replay.py`), 3D drawing (`scene_view.py`) |
| `scenarios/` | `toy_line.json` (5 machines, 3 workers, 2 products), `wip_conveyor_line.json` (+ WIP areas, belt), `assembly_line.json` (split + 6-to-1 kit), `transport_line.json` (batches, operator / handler / forklift), `mm1_benchmark.json`, `sweeps/transport_movers.json` |
| `tests/` | schema, layout, engine features, replay, KPI and analytical benchmark tests |
| `docs/` | **program documentation** (`program_documentation.md`: use, workflows, every module), architecture, event-log spec, scenario schema, design notes on assembly and material handling |

## Features
- **Machines and processes:** time distributions (constant, exponential, uniform, triangular, normal,
  lognormal), capacity, setup / changeover times, per-product times, breakdowns (MTBF / MTTR, optionally
  interrupting the job), planned maintenance, finite input buffers with blocking.
- **Products and routings:** routing steps with skills, rework and branching (`goto`), scrap per step,
  amounts per part (e.g. `kg=40; m=12`) and rate-based times (12 m at 4 m/min = 3 min).
- **Assembly, kitting and splitting** (bill of materials): N identical parts → 1, different parts → 1,
  purchased parts, multi-level BOMs, 1 → N splits by count or amount; kit buffers and per-assembly KPIs.
  Design notes: `docs/assembly_design.md`.
- **Storage (WIP) areas and conveyors:** pallet places with lanes, aisles and stacking levels, minimum
  dwell time and pick rules (`fifo`, `oldest_ready`, `lane_fifo`, `lane_block`); belts with speed and
  capacity.
- **Generator machines:** machines that produce without input, following a campaign plan, onto a
  limited number of output places.
- **Material handling:** transfer batches moved by the machine's operator, handlers, forklifts or pallet
  trucks with drivers; task priorities, `fifo` / `nearest` dispatch, orthogonal aisle paths; distance-based
  or measured trip times. Design notes: `docs/material_handling.md`.
- **Shift and break calendars** for people, vehicles and machines.
- **Scrap bins and supplies:** collected scrap becomes parts with their own routing; consumables with
  reorder point and deliveries from a depot.
- **Orders and cost:** release and due dates, on-time share and lateness; cost per hour of machines,
  people and vehicles, material and WIP holding cost; time-driven activity based cost per product and order.
- **Results:** throughput, lead time, utilisation, WIP (with a Little's-law check), OEE, bottleneck
  (active period method), transport, area, people and cost KPIs; replications with 95 % confidence
  intervals; baseline comparison; Plotly charts; results workbook with an *Info* sheet.
- **Editor:** tabs *Layout · Process · Logistics · Run · Results*, drawing tools for machines, areas,
  walls and conveyors, measuring, multi-select and align, undo / redo, editable tables with paste from
  Excel, values checked as they are typed, model check with clickable warnings, templates and autosave.
- **Excel:** template with a worked example and a guide sheet; import lists every problem with
  sheet, row and column.
- **Experiments:** `factsimod-sweep` runs a parameter grid with replications on all cores, checks
  acceptance criteria and names the cheapest combination that meets them.

## Known limitations
- Kits are not matched to orders: any parts of the right type form a kit.
- No built-in optimisation; use parameter sweeps.

## Acknowledgements
Parts of the code and documentation were developed with the assistance of
Claude (Anthropic), an AI coding assistant.

## Citation
If you use factsimod in your work, please cite it via Zenodo:
[https://doi.org/10.5281/zenodo.25178417](https://doi.org/10.5281/zenodo.25178417)

## License
GNU Affero General Public License v3.0 (see `LICENSE`).
