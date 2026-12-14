# Assembly, kitting and splitting – design notes

## 1. Cases to cover (industrial-engineering view)

| Case | Example | Model |
|---|---|---|
| Same parts, N → 1 (batching / packing) | 6 shirts → 1 box | `BOX.components = {SHIRT: 6}` |
| Different parts (assembly) | 2 legs + 1 top → 1 table | `TABLE.components = {LEG: 2, TOP: 1}` |
| Parts from different machines / lines | legs from SAW, tops from CNC | each component keeps its own routing; it ends at the assembly station |
| Carrier + parts | body + 4 wheels → car | the carrier is just one more component: `{BODY: 1, WHEEL: 4}` |
| Purchased parts that need no work | screws, cartons | component with an **empty routing** – it arrives and goes straight to the assembly station |
| Multi-level BOM | sub-assembly → final assembly | an assembled product can itself be a component of another one |
| 1 → N (splitting / disassembly) | 1 carton → 6 units | `output_qty = 6` (works together with any BOM: 2 A → 3 B is allowed) |
| Combined | 6 × A (from M1) + 1 carton (bought) → 2 packs | `components = {A: 6, CARTON: 1}, output_qty = 2` |

This is the classic **bill of materials (BOM)** with one level stored per product; deeper levels come from chaining.

## 2. Modelling decisions (system-design view)

1. **BOM lives on the product being made** (`Product.components`, `output_qty`, `kit_buffer`).
   Its **first routing step is the assembly operation** (machine type, worker skill, time = machine's
   process time for that product). Later steps are ordinary operations on the new part.
2. **A component goes to the assembly after its own routing** instead of to the sink. Each product
   can be a component of at most one assembled product (otherwise its destination would be ambiguous).
3. **An assembled product has no arrivals** – it is born at the assembly station.
4. **Matching rule = by product type** (any 6 A's make a box). Order-specific matching
   (kit for order #17 only) is a possible later extension.
5. **Kit lanes**: every assembly machine keeps one waiting lane per component.
   `kit_buffer = k` limits each lane to `k × qty` parts (room for k complete kits). A full lane
   blocks the upstream machine (blocking after service), exactly like a finite input buffer.
   Per-component lanes make the classic kitting **deadlock impossible**: 6 A's can never take
   the room the missing B needs. Empty `kit_buffer` = unlimited lanes.
6. Components waiting at the station **park in the machine's WIP area** when it has a free slot
   (for the picture and the area statistics), otherwise they wait in front of the machine. For
   assembly inputs the lane limit – not the area – blocks upstream (an area full of A's must
   not block the B's).
7. **Several machines of the assembly type**: a component goes to the machine whose kit is
   closest to complete (fill one kit before starting the next), then conveyor link, load and distance.
   Machine capacity > 1 lets several kits be assembled at once.
8. Breakdowns, setups, workers and conveyors work unchanged at assembly stations.

## 3. Simulation logic (DES view)

```
component part:  arrive → own routing → reserve kit-lane slot (blocks its last machine if full)
                 → travel (belt if any) → park → kit_in  ... waits ...  consume (disappears)
assembler (one SimPy process per machine × assembled product):
   wait until every lane holds ≥ qty → take one kit → request machine
   → consume components (free lanes / area slots) → create output_qty new parts (arrive @ machine)
   → worker + process time → finish → for each new part: reserve its next step (blocked if full)
   → release machine → new parts continue routing step 2.. → sink
```

* **Lead time** of an assembled part counts from the **earliest arrival of any of its components**
  (recursively through sub-assemblies) – logged as `attrs.born` on the new part's `arrive` event.
* **WIP** counts physical pieces: `arrive +1`, `exit −1`, `consume −1`.
* Events: `kit_in` (component reaches the assembly station) and `consume` (component is used up;
  `attrs.into` = new part ids). Each new part: `arrive` with `loc = machine`, `attrs.from = [component ids]`.

## 4. Where it is implemented

| Layer | What it holds |
|---|---|
| `scenario/models.py` | `Product.components / output_qty / kit_buffer`; BOM validation (unknown product, self-use, cycles, two parents, arrivals on assembled products, missing assembly step) |
| `engine/core.py` | reservation of the next station (`_reserve_next`), kit lanes, assembler process, consume / kit_in events, lead-time `born` |
| `engine/eventlog.py`, `docs/event_log_spec.md` | `kit_in`, `consume` |
| `analytics/kpi.py` | WIP with consumes, throughput by product, lead time from `born`, assembly table (kits, components used, mean kit wait per component, **limiting component** = the one that completed the kit most often) |
| `ui/replay.py` | consumed parts disappear, queues include kit lanes, `kit_status(machine, t)` |
| `ui/app.py` | Assembly (BOM) editor, live kit badges, assembly results table, Little's-law note |
| `scenario/excel_io.py` | **BOM** sheet (product, component, qty, output_qty, kit_buffer); products with no Routings rows = purchased components |
| `layout/validate.py` | soft warnings: component never supplied, WIP area smaller than one kit |
| tests | `tests/test_assembly.py` |

## 5. Interpreting results

* **Limiting component** high for one input → that feeder line is the assembly's bottleneck.
* **Kit wait** long for a component → it arrives too early / too much of it (excess inventory);
  balance the feeding rates (e.g. 6 A per B means A must arrive 6× as often).
* Components piling up with no kits completing → a component is never supplied (validation warns).
