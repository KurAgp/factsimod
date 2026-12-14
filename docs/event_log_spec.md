# Event log specification

One row per event, sorted by `t` (minutes). Columns:

| Column | Type | Meaning |
| --- | --- | --- |
| t | float | Simulation time of the event |
| entity | str | Machine id, worker id (`<pool>-<n>`), part id (`P<n>`) or WIP area id (lane events) |
| etype | str | `machine`, `worker`, `part`, `mover`, `area` |
| event | str | see below |
| loc | str | Station id where it happens (`source`, `sink`, machine id, WIP area id) |
| x0, y0, x1, y1 | float | Start / end position in metres (move, arrive, exit) |
| dur | float | Duration for `start` (processing) and `move` (travel) |
| attrs | dict | product, op index, worker, part, dist (m) … |

Events
- `arrive` (part): created at source; x0,y0 = source.
- `move` (part, worker): travel from (x0,y0) to (x1,y1) over [t, t+dur]; attrs.dist (m),
  attrs.path = obstacle-free polyline `[[x, y], ...]` actually travelled (speed is constant along it, so
  consumers interpolate by arc length), attrs.via = conveyor id when the part rides a belt.
- `queue` (part): joins the queue of machine `loc`.
- `start` / `finish` (machine and part): processing interval; dur on start.
- `down` / `up` (machine): breakdown interval.
- `blocked` (machine): finished part cannot leave because the next machine's finite input buffer
  (`queue_capacity`) is full. Logged when the block ends, with `t` = block start and `dur`; attrs.by = blocking machine.
  A generator logs it when every output place holds a pallet, so no fill can start: attrs.reason =
  `output_full`, attrs.by = "" (the block ends with a `pickup` from its output).
- `changeover` (machine): a generator switches product at a campaign change; t = start, dur = the machine's
  setup time; attrs.from / attrs.to = products. No fill runs meanwhile.
- `area_in` (part): parks in WIP area `loc`; x0,y0 = slot; attrs.machine = machine it waits for;
  attrs.lane, attrs.pos (1-based, pos from the lane's entry end) and attrs.level (1 = floor) name the pallet
  place. A place (lane, pos, level) holds one part at a time; level k > 1 only when level k-1 is taken.
  attrs.born_at = when the part was made (finish at its previous station, arrival for parts from the source),
  attrs.origin = that station (machine id or `SOURCE`); in a ruled area also attrs.key = its lane key.
- `area_out` (part): leaves WIP area `loc` (its machine is free); followed by a `move` to the machine;
  attrs.lane / pos / level = the place it leaves, attrs.age = minutes since born_at. In a ruled area a top
  pallet always leaves before the one below, and never before attrs.age >= min_dwell.
- `ready` (part): in an area with `min_dwell` > 0 the part has aged enough to leave (logged at
  born_at + min_dwell, or on arrival when it is already that old); attrs.machine, born_at, age, lane/pos/level.
- `lane_open` (etype `area`, entity = loc = area id): a free lane takes a key; attrs.lane, attrs.key,
  attrs.parts (places reserved in it, incl. parts still on the way).
- `lane_close` (etype `area`): attrs.why = `full` (its last place was reserved) or `timeout`
  (`lane_close_after`): the lane takes no more parts; parts reserved before may still arrive. why = `empty`:
  the last part left, the lane is free again (logged after that part's `area_out`).
- `starved` (machine): the machine was idle while parts for it stood in its ruled area but none could go
  (not aged, under another pallet, behind the lane head or lane not released). Logged when it ends, with
  t = start and dur; attrs.reason = `not_ready`, attrs.area.
- `kit_in` (part): a component reaches assembly machine `loc` and waits in its kit lane; x0,y0 = where it
  parks; attrs.product = component, attrs.kit = product being assembled.
- `consume` (part): the component is used up by an assembly at `loc` and disappears (counts like `exit` for
  WIP); attrs.into = new part ids, attrs.kit, attrs.wait = minutes it waited in the kit lane.
- `arrive` at a machine (`loc` = machine id): a part created by an assembly or split; attrs.from = consumed
  component ids, attrs.born = earliest arrival among them (lead-time start). Followed directly by `start`
  (it never `queue`s). Machine `start` of an assembly also carries attrs.parts / attrs.consumed.
  A generator's part `arrive`s when its fill starts, on its output place: x0,y0 = the place,
  attrs.product, attrs.place (1-based; absent when output places are unlimited). Its `start` / `finish`
  (machine and part, op 0) are the fill; it then waits on the same place: `pile_in` at the finish, `pickup`
  when it leaves (a mover, or attrs.mover `SELF` once the next station has room). The place is free from the
  `pickup` on.
- `pile_in` (part): put on the transfer pile beside station `loc` to wait for its batch / mover; x0,y0 = pile;
  attrs.to = next machine type or SINK. At a generator: x0,y0 = its output place, attrs.place (1-based);
  logged for every generated part, with or without a transport rule.
- `pickup` (part): taken from the pile; attrs.mover (unit id, `SELF` or `<machine>-OP`), attrs.role
  (handler / forklift / pallet_truck / operator / self), attrs.ready = time the batch was complete,
  attrs.leg = "FROM>TO"; attrs.driver when the vehicle has a driver.
- `drop` (part): unloaded at station `loc` by attrs.mover (+ attrs.driver). Into a WIP area with levels the
  vehicle unloads at the part's place; the unload time then includes `stack_time` per pallet lifted
  onto an upper level.
- `move` (mover, etype `mover`): handler / forklift / pallet truck / operator travel; attrs.role, attrs.load
  (0 = empty, driven at the pool's `speed_empty`), attrs.handling (load + unload minutes of that trip),
  attrs.leg, attrs.trip, attrs.driver. Part moves carry attrs.leg (transport KPIs) and, when riding,
  attrs.via = mover id and attrs.handling.
- `task_wait` (etype `mover`, entity = vehicle, task queue): a trip task got its vehicle; t = when the
  task was ready (all its parts had room), dur = wait until a vehicle (and driver) took it; attrs.leg,
  attrs.priority, attrs.driver.
- `no_driver` (etype `mover`, entity = vehicle): the vehicle stood free while a task it could serve waited and
  no driver was free; t = start, dur. (A driver walking over to the vehicle is a worker `move` with
  attrs.role = `driver`, attrs.to = vehicle id.)
- `drive` (etype `worker`, entity = driver): the driver was on vehicle attrs.mover over [t, t+dur]; x0,y0 =
  where they got on, x1,y1 = where they got off (they stay there until walking on).
- `away` (machine): the machine stood still while its operator carried a batch; t = start, dur.
- `off` / `on` (worker, mover or machine; calendars): the entity goes away for a break or the end of
  its shift (`off`, logged when it actually leaves - after finishing the task in hand) and comes back
  (`on`). attrs.reason = `break` | `shift`; on `off` also attrs.until (planned return) and attrs.late
  (minutes after the scheduled start, spent finishing the task). A machine's `loc` is its id.
- `state` (machine): idle / busy / blocked / down transitions.
- `exit` (part): leaves at sink.
- `scrap` (machine): material lost at a step with `scrap_rate` > 0, logged at its `finish`;
  attrs.part, product, op, amounts = {attribute: amount lost}. A product change with `setup_scrap`
  logs one with attrs.setup = true, product = the new product and no part.
- Supplies: a delivery is a part: `arrive` at the depot (loc = item, attrs.supply = machine, product =
  item, qty), its moves / pickup / drop as any leg starting at the item, and `consume` at the machine (attrs.supply,
  qty) when it fills the stock. A machine with supplies logs attrs.use = {item: amount} on its `start`; a job
  waiting for a consumable logs `starved` with attrs.reason = `supply`, attrs.item.
- Scrap bins: a full bin is a part; its `arrive` (loc = machine, x0,y0 = its access point) has
  attrs.bin = the machine. A part whose product has a `sink` station logs `exit` with attrs.at = that station
  (x0,y0 = its point; loc stays `sink`).

Amounts: when the part's product has `attrs`, its `arrive` event carries attrs.part_attrs = the amounts
it was made with, `exit` and `consume` carry attrs.part_attrs = the amounts it left with (after scrap). Without
amounts these keys are absent.

Rework, orders, interrupting failures and maintenance (attrs only; absent when the feature is not used):
- Rework / branching: a part `finish` (and the machine `finish`) whose step has `goto` and sent the part
  somewhere other than the next step carries attrs.next = the 1-based step it goes to (<= its own step =
  rework, further on = skip).
- Orders: `arrive` (at the source, and of parts assembled from order parts) and `exit` carry
  attrs.order = the order id.
- Interrupting failures (`Machine.preempt`): `down` carries attrs.preempt = true. The running job's machine
  `start` is cut at the failure (dur = work done before it) and the rest is logged at the repair as another
  machine `start` with attrs.resume = true (product, op, worker, part; no supply use). The part's own
  `start` / `finish` are not repeated. Sum of the machine `start` durations = processing time.
- Planned maintenance: `off` / `on` of a machine with attrs.reason = `maintenance`.

Activity based cost (attrs only):
- A machine `start` whose job includes a setup (product change, `Machine.setup_time`) carries attrs.setup =
  its minutes (included in dur).
- A part `pickup` by a vehicle or an operator carries attrs.trip = the number of that trip, the same as on the
  vehicle's loaded `move`; the machine `away` of an operator trip carries it too.

Paths: with `run.diagonal_moves = false` every attrs.path leg is parallel to x or y.

Rules: append-only; no UI data; a new event type requires updating this file,
`EventType`, `Replay`, KPIs and tests together.
