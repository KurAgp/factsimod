# Scenario schema

Units: metres, minutes, metres/minute. See `src/factsimod/scenario/models.py`.

| Object | Fields |
| --- | --- |
| Layout | width, height, cell, obstacles[Rect x,y,w,h], wip_areas[WipArea], conveyors[Conveyor] |
| WipArea | id, x, y (lower-left), w, h, capacity (null = places × levels that fit), machines[ids], color, slot_w, slot_h, gap, levels, lane_dir, aisle_every, aisle_w, rotation, min_dwell, pick_rule, lane_key, lane_close_after |
| Conveyor | id, start, end (machine id / SOURCE / SINK), speed (m/min), capacity (null = ∞), points[[x,y]], width |
| MachineType | id, w, h, color, height, cost_hour |
| Machine | id, type, x, y (centre), rotation (degrees counter-clockwise, 90° steps in the editor; 0 = front / access side faces -y; turns the blocked footprint, access point and pile point), process_time{product: Dist}, default_time, setup_time, mtbf, mttr, capacity, queue_capacity, generator, output_slots, campaign[CampaignItem(product, duration, count)], start_offset, calendar, rate_attr, scrap_bin, scrap_product, setup_scrap, preempt, pm_every, pm_time |
| Buffer | id, x, y, capacity |
| WorkerPool | id, skill, count, speed, home_x, home_y, skills, calendar, cost_hour |
| Product | id, color, routing[Operation(machine_type, skill, scrap_rate, goto)], components, output_qty, kit_buffer, attrs, output_per, sink, cost |
| Supply | item, machine, use_per, use_attr, unit_qty, reorder_point, initial, source_x, source_y |
| Arrival | product, interarrival (Dist), quantity, source_x, source_y, order, start, due |
| RunSettings | horizon, warmup, seed, replications, part_speed, sink_x, sink_y, ..., wip_cost_hour |

Every field below has a default that switches its feature off, so a scenario uses only what it sets.

Dist kinds: const(a) · exp(mean a) · uniform(a, b) · tri(low a, mode b, high c) ·
normal(mean a, std b, truncated at 0) · lognormal(mean a, std b).

## Machines, buffers and breakdowns
- `Machine.queue_capacity` (int | null, default null = unlimited): input buffer slots; parts reserve a slot before travelling, a finished part blocks its machine until the next buffer has room.
- `MachineType.height` (m, default 1.2): visual height in the 2.5D view.
- `Machine.mtbf` / `mttr`: breakdowns (the running job is finished first unless `preempt`, see below).

## WIP areas, conveyors and Excel
- `Layout.wip_areas` (default []): staging zones. A part bound for one of `machines` reserves a slot in
  the area (upstream blocks while full), parks there, and walks to the machine once it is free.
- `Layout.conveyors` (default []): belts between two stations. Moves from `start` to `end` ride the belt
  at `speed`; `capacity` limits parts on the belt. `points` empty = straight start→end access points.
  Machine choice prefers a machine reachable by belt from the current station.
- `Dist` validates its parameters (uniform/tri/normal/lognormal need b, tri needs c and a ≤ b ≤ c,
  exp/lognormal mean > 0).
- Excel: format defined in `excel_io.FORMAT`; sheets Layout, ProcessTimes, Products, Obstacles,
  WipAreas, Conveyors and a Guide sheet. Missing optional sheets keep the app's values.
  `factsimod-template out.xlsx` writes a worked example.

## Material handling (see `docs/material_handling.md`)
- `Scenario.movers` (default []): `MoverPool(id, kind = handler | forklift, count, speed m/min, capacity parts/trip
  or null = whole batch, home_x, home_y)`.
- `Scenario.transport` (default []): `TransportRule(start, end, batch = 1, max_wait = null, movers = {"SELF": 1},
  handling = 0, time = null)`. start: machine id / type / SOURCE / *; end: machine type / SINK / *.
  movers: shares of `SELF`, `OPERATOR` and mover-pool ids. A rule with batch 1, SELF only, no time and no
  handling behaves exactly like no rule.
- `RunSettings.operator_speed` (m/min, default 60): operators carrying batches.
- Excel: optional sheets **Movers** and **Transport** (`movers` as text, e.g. `OPERATOR:60; FL:40`).

## Assembly / kitting / splitting (see `docs/assembly_design.md`)
- `Product.routing` defaults to [] (a purchased part that goes straight to its assembly).
- `Product.components` (dict product → qty, default {}): bill of materials. Non-empty = the product is
  *assembled*: `routing[0]` is the assembly operation, the product must have no arrivals.
- `Product.output_qty` (int, default 1): parts created per kit; > 1 = splitting (1 carton → 6 units).
- `Product.kit_buffer` (int | null, default null = unlimited): room per component lane, in kits; a full
  lane blocks the feeding machine.
- Rules (validated): components exist, qty ≥ 1, not itself, each product feeds at most one assembly,
  no BOM cycles. Soft warnings: component never supplied, unbalanced supply, WIP area smaller than a kit.
- Excel: optional **BOM** sheet (product, component, qty, output_qty, kit_buffer); products without
  Routings rows (listed in Products, BOM or Arrivals) get an empty routing.

## Pallet places
The defaults give a plain grid of 0.7 m places.
- `slot_w`, `slot_h` (m, default 0.7 / 0.7): pallet size along x / y.
- `gap` (m, default 0): clearance between pallets (within a lane and between lanes).
- `levels` (int, default 1): pallets stacked on one place.
- `lane_dir` (`"x"` | `"y"`, default `"x"`): the axis a lane runs along.
- `aisle_every` (int, default 0 = none) / `aisle_w` (m, default 0): an aisle after every n lanes.
- `rotation` (0 | 180, default 0): 0 = lanes fill from their low-coordinate end (entry at -x / -y),
  180 = from the high end.
- Places: as many lanes and places per lane as fit (`WipArea.grid()`); the cells are spread evenly over the
  rectangle, aisles keep their width. Fill order: lane 1 from the entry end to the back; on each place the
  bottom level first. `slots()` returns `(x, y, level)` of every usable place, never twice;
  `places()` adds lane / pos (1-based, pos counted from the entry end); `room()` = lanes × places × levels.
- `capacity` null = `room()`. A larger capacity is cut to `room()` (`size()`) and the layout check warns.
  Other warnings: pallet larger than the area, places sticking out of the area.
- Engine: a part reserves a place on the way (lowest free index) and gets the lowest empty level of that
  place when it arrives, so a pallet never stands on an empty level. With `levels` > 1 the top pallet always
  leaves first.
- Excel: `WipAreas` columns `slot_w, slot_h, gap, levels, lane_dir, aisle_every, aisle_w, rotation`
  (empty = default).

## Minimum dwell and pick rules
By default parts go to their machine in arrival order.
- `min_dwell` (min, default 0): a part may leave the area only once it is `min_dwell` old. Age counts from
  `born_at` = the moment the part was made: its finish at the previous station (arrival time for parts that
  come straight from the source). Transport time to the area therefore counts towards the dwell.
- `pick_rule` (default `"fifo"`), which part a free machine takes:
  - `fifo`: the part that entered the area first (among top pallets); if it is not ready, nobody goes.
  - `oldest_ready`: the oldest (`born_at`) of the ready top pallets.
  - `lane_fifo` (flow lane): a lane fills from pos 1 to its end and is emptied from pos 1 on; only the head
    of a lane (top pallet of its first occupied place) may go, and only when ready. Places freed at the head
    are not refilled until the lane is empty (pallets do not slide forward).
  - `lane_block` (one open end): a lane closes when its last place is taken or `lane_close_after` minutes
    after it opened; once every part in a closed lane has arrived and is ready it is emptied last-in
    first-out (highest pos, top level first). No part enters a closed lane until it is empty.
- `lane_key` (`"none"` default | `"product"` | `"origin"` | `"origin+product"`): a lane holds parts of one
  key at a time (`origin` = station the part comes from, a machine id or `SOURCE`). A part waits upstream
  when no lane takes its key (an open lane of that key with room, or a free lane).
- `lane_close_after` (min, default null): only for `lane_block`; null = a lane closes only when full (the
  layout check warns: a lane that never fills is never emptied).
- An area is *ruled* (`WipArea.ruled`) when `min_dwell` > 0, `pick_rule` ≠ fifo, `lane_key` ≠ none or
  `levels` > 1. Each machine it feeds then pulls its next part by the rule; parts reserved for one machine
  are taken only by that machine. Not supported in front of an assembly machine (error); levels > 1 alone is
  allowed there but kits take components in arrival order.
- Excel: `WipAreas` columns `min_dwell, pick_rule, lane_key, lane_close_after` (empty = default).

## Generator machines
- `Machine.generator` (bool, default false): the machine waits for no input. It fills one part after the
  other (fill time = its processing time `default_time` / `process_time[product]`) of the product its plan
  names. That product's routing step 1 must be the machine's type; the part goes on with step 2 (or to the
  sink / its assembly). Routings never send parts to a generator: a later step on a type whose machines are
  all generators is an error, and an `Arrival` of a product whose step-1 type has only generators is ignored
  (warning). On a type mixing generators and normal machines, routed parts go only to the normal ones.
- `Machine.output_slots` (int ≥ 1, default null = unlimited): pallet places at the generator's output,
  **the one being filled included**. A fill starts only on a free place; with every place taken the
  generator is `blocked` until a part is picked up. The places form a row of 0.7 m pallets (0.8 m pitch)
  starting at the machine's pile point and running sideways away from it; place 1 is where movers pick up.
- `Machine.campaign` (list of `CampaignItem`, default empty): the product plan, repeating in order.
  `CampaignItem.product`, `duration` (min on the plan clock) or `count` (parts); neither = this product from
  then on (last item only); not both. A duration item ends at a fixed time (start of the plan + the
  durations before it), so a plan of durations never drifts; a count item ends with its last part. The
  switch happens at the first fill start at or after the item's end (a running fill is finished first).
  Empty campaign = the one product whose routing starts on the machine's type (error if there are several).
- Changeover = `Machine.setup_time`: for a generator it is applied when the plan switches
  product, as a separate `changeover` stop (it is part of the new item's duration), not added to a fill.
  No setup time = the product switches at once (the layout check warns when a campaign changes product).
- `Machine.start_offset` (min, default 0): the plan starts this much later; until then the machine makes the
  first item (it runs that much longer), so lines do not all change product at the same time.
- Breakdowns (`mtbf` / `mttr`) work as for every machine (a failure waits for the running fill).
  `capacity` and `queue_capacity` are ignored for a generator (warning). A generator in a WIP area's
  `machines` list is an error.
- Excel: `Machines` columns `generator` (yes / empty), `output_slots`, `start_offset`; optional sheet
  `Campaigns` (machine, product, duration, count; rows in plan order).

## Vehicles, drivers, task priority, orthogonal paths
By default movers are taken first-come first-served from their pool and paths may run diagonally.
- `WorkerPool.skills` (list, default empty): extra skills besides `skill` - more operations, or vehicle
  licences. All people are one resource: a worker may operate a machine and drive.
- `MoverPool.kind` `"pallet_truck"`; further fields: `speed_empty` (m/min without load, null = `speed`),
  `handling` (load + unload min per trip; a transport rule's own `handling` > 0 replaces it on that leg),
  `stack_time` (extra min per pallet put on an upper level of a WIP-area place), `can_stack` (default true;
  false = pallets go only on empty floor places, never on top of another), `driver_skill` (null = the unit
  drives itself; else it runs only with a free worker of that skill - who may leave one vehicle and walk
  to another, e.g. 1 driver for 2 forklifts).
- `TransportRule.priority` (int, default 0; **higher = served first**) and `mode` (`"share"` default = draw a
  mover by the shares; `"first_free"` = any listed vehicle pool, whichever has a free vehicle first - SELF /
  OPERATOR are not allowed then).
- `RunSettings.dispatch` (`"fifo"` default | `"nearest"`): among tasks of equal priority a free vehicle takes
  the oldest (with the nearest free vehicle) or the closest one. `RunSettings.diagonal_moves` (default true;
  false = paths only along x / y, 4-neighbour A* and L-shaped smoothing - forklift aisles; distances become
  Manhattan-like).
- Task queue: drivers, a priority ≠ 0, a first-free rule or nearest dispatch switch it on
  (`Scenario.uses_tasks`). A trip becomes a task once its parts have room at the next station; a vehicle
  is assigned only when it **and** a driver are free (the driver seated on it, or the one who gets there
  first). Without these settings the first-come first-served pool is used.
- A vehicle delivering to a WIP area with levels > 1 drives to the part's place and unloads there (lifting
  costs `stack_time`); a vehicle that cannot stack reserves only empty floor places (in lane areas it skips
  the upper levels of the lane).
- Excel: `Workers.skills`; `Movers` columns `speed_empty, handling, stack_time, can_stack, driver_skill`;
  `Transport` columns `priority, mode`; `Run` columns `diagonal_moves, dispatch`.

## Shift and break calendars
No calendars = everyone and everything available all the time.
- `Scenario.calendars` (list of `Calendar`): `id`; `shifts` [(start, end)] in minutes from midnight (end up to
  start + 1440, past 1440 = into the next day; no shifts = all day); `breaks` [(start, minutes)] from midnight,
  taken every day they fall inside working time (a night-shift break may be after midnight); `days` (working
  days per week from Monday, default 7; a shift belongs to the day it starts); `stagger` (the k-th member of a
  pool takes each break k × its length later). Time 0 = Monday 00:00.
- `WorkerPool.calendar`, `MoverPool.calendar` (all units of the pool) and `Machine.calendar` (None = always on).
- Rule: at a scheduled break / end of shift a member takes no new task; it finishes the task in hand
  (non-preemptive), then goes `off`. A break lasts its full length from then; off-shift time ends at the next
  shift start. A machine goes off like a breakdown (waits for running jobs, then holds all its slots).
- Text form (UI and Excel): shifts `06:00-14:00; 14:00-22:00; 22:00-06:00`, breaks `10:00/15; 12:00/30`.
- Excel: optional sheet `Calendars` (id, shifts, breaks, days, stagger) and a `calendar` column in
  `Machines`, `Workers`, `Movers`.

## Product amounts, rate-based times, scrap
No amounts = parts are only counted, times are minutes per part.
- `Product.attrs` {name: amount}: amounts one part carries (kg, m, l …; amounts, not ratios such as kg/m).
  Parts get them when they are made (arrival, generator fill). An assembled part gets the amounts of the
  parts its kit consumed, shared over the parts it makes (its own `attrs` add names the kit does not have).
- `Machine.rate_attr` (None): with a name, the machine's times (`default_time`, `process_time`) are *rates* in
  that amount per minute and a job takes amount / drawn rate minutes (12 m at 4 m/min = 3 min; an
  assembly job: the amount of all parts it makes). Every product on the machine needs that amount (a model
  check error otherwise). Setup / changeover times stay minutes.
- `Operation.scrap_rate` (0..1, default 0): share of the part's amounts lost at this step (all of its amounts
  shrink; a `scrap` event records what was lost). Scrap bins (below) collect this scrap.
- `Product.output_per` ("attr/amount", e.g. `m/5`; assembled products only, instead of `output_qty`): a kit
  makes one part per full amount and one more for the rest (17.5 m -> 5, 5, 5, 2.5); every amount is
  shared in the same proportion.
- Text form (UI and Excel): `kg=40; m=12` (`:` instead of `=` and decimal commas are read too).
- Excel: `attrs` column in `Products`, `rate_attr` in `Machines`, `scrap_rate` in `Routings`, `output_per` in
  `BOM`. A workbook without the `attrs` column keeps the app's amounts.

## Scrap bins and recycling
By default scrap is only counted and parts leave at the run's sink.
- `Machine.scrap_bin` ("attr/amount", e.g. `kg/50`) + `Machine.scrap_product` (both or neither): the scrap of
  the machine (its steps' `scrap_rate`, its `setup_scrap`) fills a bin; each time the bin holds the amount, a
  part of `scrap_product` is created beside the machine (arrive attrs.bin = machine, part_attrs = the bin's
  content) and an empty bin takes its place (no blocking). The full bin is an ordinary part: its product's
  routing (e.g. a scrap processing station, a normal machine with `rate_attr`), transport rules (start = the machine or its type)
  and the task queue carry it.
- `Machine.setup_scrap` {attr: amount}: lost at each product change (setup / generator changeover); a `scrap`
  event with attrs.setup = true and no part.
- `Product.sink` (machine or WIP area id; None = the run's sink): its parts leave the system there after their
  last step (a WIP area: its centre), e.g. recycled scrap at a collection area. Transport rules reach it with
  end = `SINK`.
- KPIs: full bins are no product (not in throughput / cycle time / output); `amounts.bins` per machine (full
  bins, per hour, recycled, scrap still in the bin), `amounts.recycled`, `scrap_by_product`; setup scrap
  counts as made and scrapped (balance made = output + scrap + in system still holds).
- Excel: `Machines.scrap_bin`, `scrap_product`, `setup_scrap` (`kg=2`), `Products.sink`.

## Supplies / consumables
- `Scenario.supplies` (list of `Supply`): `item` (name; also the `start` of its transport rule), `machine`,
  `use_per` (amount used per part, or per unit of `use_attr`, an amount attribute such as m), `unit_qty` (one
  delivery), `reorder_point`, `initial` (None = reorder_point + unit_qty), `source_x/y` (depot).
- Rule: at each job start (normal job, generator fill, assembly) the machine takes the job's use from its stock;
  if the stock is short it waits (`starved`, attrs.reason = supply, item) and orders enough to cover the job.
  After each use, deliveries are ordered while stock + on order <= reorder_point. A delivery is a part named
  after the item: `arrive` at the depot (loc = item, attrs.supply = machine, qty), carried by the transport
  rule `item -> machine type` (or `item -> *`; vehicles, drivers, task priority as any leg; no rule = it moves
  on its own) and `consume`d at the machine, where it fills the stock.
- Machine `start` events carry attrs.use = {item: amount} on machines with supplies.
- KPIs: `supplies["item@machine"]` (ordered, deliveries, by_mover, used, used per hour, stock_out_min / share /
  count, lead_mean = order to delivery, stock_end); `machine_not_ready` does not count supply waits.
- Excel: optional sheet `Supplies` (item, machine, use_per, use_attr, unit_qty, reorder_point, initial,
  source_x, source_y); Transport.start may name an item. The template's PACK-1 uses TAPE.

## Rework, orders, failures / maintenance, cost
- `Operation.goto` ({step: share}, 1-based steps, shares 0..1 adding up to <= 1, default {}): after this step
  that share of the parts goes to that step instead of the next one (earlier or the same step = rework loop,
  later = skip). Not on (or back to) step 1 of an assembled or generator-made product; the normal next step is
  not a target. Excel `Routings.goto` = `1=0.05; 4=20%`.
- Orders = arrival streams: `Arrival.order` (id; streams with the same id form one order, each needs a
  `quantity`), `start` (min, default 0: the stream begins then; const 0 inter-arrival = all parts at once),
  `due` (min, needs an order). An inter-arrival time of const 0 needs a quantity.
- `Machine.preempt` (bool, default false): a failure stops the running job at once; it goes on after the repair
  (not on generators). `Machine.pm_every` (min, None = no planned maintenance) / `pm_time` (min, 0 < pm_time <
  pm_every): the machine goes off for maintenance every `pm_every` minutes of clock time, after finishing the
  running job (like a calendar break; it counts as not planned time, not as a failure).
- Cost (all default 0 = not costed): `MachineType.cost_hour` (per machine and available hour),
  `WorkerPool.cost_hour` / `MoverPool.cost_hour` (per person / vehicle and available hour), `Product.cost`
  (per part entering; assembled products are costed through their components), `RunSettings.wip_cost_hour`
  (per part and hour in the system).
- Excel: `MachineTypes.cost_hour`, `Machines.preempt / pm_every / pm_time`, `Products.cost`, `Routings.goto`,
  `Workers.cost_hour`, `Arrivals.order / start / due`, `Run.wip_cost_hour`, `Movers.cost_hour`.

## Checks on run settings
- `RunSettings`: `horizon` > 0, 0 <= `warmup` < `horizon`, `replications` >= 1, speeds > 0, `wip_cost_hour` >= 0.
