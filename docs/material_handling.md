# Material handling – design notes

## What is modelled
Shop-floor practice: the operator processes parts and **collects them beside the machine**. When a
pile is big enough, **someone moves it**: the operator (the machine stands still), a material
handler or a forklift driver. A `TransportRule` describes this per leg.

| Field | Meaning |
|---|---|
| `start` | machine id, machine type, `SOURCE` or `*` |
| `end` | next machine type, `SINK` or `*` (most specific rule wins: id > type > `*`) |
| `batch` | transfer batch size: parts collected before a move |
| `max_wait` | send a smaller batch after this many minutes (empty = always a full batch) |
| `movers` | who moves it, with shares: `SELF` (parts move on their own), `OPERATOR` (operator of the sending machine), or a `MoverPool` id |
| `handling` | load + unload minutes per trip |
| `time` | measured loaded trip time (distribution); empty = distance / speed |

`MoverPool(id, kind=handler|forklift, count, speed, capacity, home)` is a group of handlers or forklifts.
`capacity` = parts per trip (empty = the whole batch).

## Simulation logic
1. When processing finishes, the part leaves the machine at once and is put on the pile beside it (`pile_in`).
   With a transfer batch, the machine does not block.
2. When the pile reaches `batch` (or `max_wait` expires), the batch is **dispatched**. One mover is drawn from the mix.
3. Each part reserves room at its next station. The batch waits on the pile while there is no room.
   Parts stay together on one machine while it has room.
4. A trip leaves early when:
   * the mover is full;
   * the destination changes;
   * the batch is bigger than the destination can hold (warning);
   * the destination is full only of parts still waiting for transport.

   This prevents batches from deadlocking each other.
5. Who carries the batch:
   * **OPERATOR:** waits for the running job, then the machine stands still (`away`) while the operator loads, walks, unloads and walks back.
   * **Handler / forklift:** walks empty to the pile, loads (`pickup`), carries, unloads (`drop`) and stays at the drop point until the next call.
   * **SELF:** parts leave together and move on their own (on a conveyor if there is one).

## Results
* **Transport time** per leg: time on the way per part, including load and unload.
* **Wait for batch**: time on the pile until the batch was complete.
* **Wait for mover**: time from batch complete to pickup.
* **Mover utilisation**: loaded, empty and idle time; loaded and empty metres; number of trips.
* **Operator away**: share of time a machine stood still because its operator was carrying.
* The live **to move** badge shows the parts currently on piles.

## Collecting input data
For each leg collect:
1. the usual pile size (= `batch`);
2. who moves it, as rough shares (= `movers`);
3. the trip time: mean, plus min and max if known. Enter it as `time`, or tune the mover `speed` so the
   distance-based time matches; the second option keeps working when the layout changes;
4. how many handlers and forklifts are available.

Validate by comparing simulated lead time and WIP with observed values before trying changes.
Typical studies: smaller batches, adding a handler, taking transport away from operators,
or moving machines closer.

## Vehicles, drivers and the task queue
* **Vehicle + driver.** A mover pool with `driver_skill` is a fleet of vehicles that need a person: a worker
  of a `WorkerPool` with that skill (in `skill` or the extra `skills`). The same person can also operate
  machines. A driver stays on the vehicle after a trip; for a task that needs another vehicle they walk
  over (`move` with role `driver`). So "X forklifts, Y pallet trucks, Z people" can be asked separately.
* **Task queue.** A trip is a task with the rule's `priority`. A free vehicle with a free driver takes the
  highest-priority task it can serve; among equal priorities the oldest (`dispatch: fifo`) or the closest
  (`dispatch: nearest`). With `mode: first_free` a rule takes whichever listed vehicle pool is free first.
* **Vehicle data.** Loaded / empty speed, load + unload time per trip (a rule's `handling` > 0 wins),
  `stack_time` for each pallet lifted onto an upper level, `can_stack = false` for pallet trucks (only empty
  floor places).
* **Aisles.** `run.diagonal_moves = false` makes every path run along x / y (forklift aisles).
* **Results.** Per vehicle: loaded / empty / *no driver* / idle share; per priority: task wait mean / p95 /
  max; per person: operations / driving / walking-to-vehicle share and trips; per leg: trips.

