# factsimod – Program Documentation

factsimod is a **digital twin of a factory floor**, written in Python. You draw the floor plan, say which
products go through which machines, who works where and how material is carried, and the program **plays the
factory forward in time**. You then watch the result as an animation in the browser and read the numbers:
how many parts came out, where they waited, which machine held the line back, how full the storage areas got
and what it all cost.

**How this document is organised**

| Part | For whom | What is in it |
|---|---|---|
| [Part I – Using factsimod](#part-i--using-factsimod) | planners, industrial engineers, anyone building or reading a model | what the program does, a first walkthrough, how to build a model, every feature as a recipe, how to read the results, Excel, experiments, troubleshooting, glossary |
| [Part II – Developer reference](#part-ii--developer-reference) | people who change the code | architecture, what happens inside a run, every module and function, tests, how to extend |

Other references: [scenario_schema.md](scenario_schema.md) (every scenario field and its default) ·
[event_log_spec.md](event_log_spec.md) (every event type) · [material_handling.md](material_handling.md) ·
[assembly_design.md](assembly_design.md) · [architecture.md](architecture.md) · [README.md](../README.md)
(quick start and feature overview).

---

# Part I – Using factsimod

## 1. What the program does

### 1.1 The idea in one picture

```mermaid
flowchart LR
    A["1 · Describe the factory<br/>floor, machines, products,<br/>people, vehicles"] --> B["2 · Check<br/>the program lists<br/>problems in the model"]
    B --> C["3 · Run<br/>the factory is simulated<br/>for days or weeks"]
    C --> D["4 · Watch<br/>animated replay of<br/>every part and person"]
    C --> E["5 · Read the results<br/>throughput, waits,<br/>utilisation, WIP, cost"]
    E --> F["6 · Change one thing<br/>and compare"]
    F --> B
```

You build a **scenario** (the model of one factory variant), run it, look at the results, change something
(one more forklift, a bigger buffer, another shift pattern) and run again. The program shows the difference
against the earlier run, so you can judge a change *before* you make it in the real system.

### 1.2 What "simulation" means here

The program uses **discrete-event simulation** (DES). It does not move time forward in small fixed steps;
it jumps from one event to the next: *a part arrives*, *a machine starts*, *a machine finishes*, *a forklift
picks up a pallet*, *a break begins*. Between two events nothing changes, so weeks of factory time take
seconds to compute.

Real factories are not exact: a job takes 3 minutes one time and 5 the next, machines break down at random.
The model describes such times as **distributions** (for example "between 3 and 5 minutes"). Because of this
randomness, one run is one possible week, not *the* week. That is why the program can **repeat a run with
different random numbers** (replications) and give a range (confidence interval) instead of one number.

Every run writes an **event log**: one line for every event. The animation and all results are made from
this log only, so what you see and what you read always agree.

### 1.3 Questions it answers – and what it does not do

Typical questions:

- How many parts per hour or per shift can this line make? Which machine is the bottleneck?
- How many forklifts, pallet trucks, drivers or operators are enough, and how long do parts wait for them?
- How much floor space (pallet places, m²) do the storage areas between processes need?
- What do breaks and shift patterns cost in output? How fast does the line recover after a break?
- Do parts rest long enough (cooling, drying) before the next step? Do products get mixed in a lane?
- Are orders finished on time? What does one part of each product really cost?

The program does **not** schedule production day by day, connect to machines (no live data), or optimise
by itself. It evaluates the variants you give it; the sweep tool (§9.4) runs many variants for you and
names the cheapest one that meets your targets.

---

## 2. Installing and starting

All commands are run inside the `factsimod/` folder.

| Task | Command |
|---|---|
| Install (once) | `pip install -e ".[dev]"` |
| Open the app | `factsimod-ui scenarios/toy_line.json` → open http://localhost:8080 in the browser |
| Open on another port | `factsimod-ui scenarios/toy_line.json 8081` |
| Open another file of the same folder | http://localhost:8080/?scenario=assembly_line.json (or *File ▸ Open…*) |
| Run without the app (KPIs + event log CSV) | `factsimod-run scenarios/toy_line.json --reps 5 --out outputs` |
| Write the Excel template | `factsimod-template template.xlsx` (an example using every sheet: generator with a campaign, 3 × 8 h shifts, amounts (kg), scrap, a supply) |
| Parameter sweep | `factsimod-sweep scenarios/transport_line.json scenarios/sweeps/transport_movers.json --csv` |
| Run the tests | `pytest -q` (207 tests) |

Without installing the commands, call the modules directly, e.g.
`PYTHONPATH=src python -m factsimod.ui.app scenarios/toy_line.json`
(`factsimod.cli` = `factsimod-run`, `factsimod.scenario.excel_io` = `factsimod-template`, `factsimod.analytics.sweep` = `factsimod-sweep`.)

The 3D view needs a browser with WebGL (any current Chrome, Firefox or Edge).

**Demo scenarios** (in `scenarios/`) – good starting points to copy:

| File | Shows |
|---|---|
| `toy_line.json` | the basics: 5 machines, 3 workers, 2 products |
| `wip_conveyor_line.json` | storage (WIP) areas, a conveyor belt, limited buffers |
| `assembly_line.json` | 1 fabric → 6 panels (split); 6 panels + 1 label + 1 carton → 1 pack (assembly) |
| `transport_line.json` | cutting, sewing, packing: batches carried by operators, a handler and a forklift |
| `mm1_benchmark.json` | a single queue, checked against queueing theory in the tests |
| `sweeps/transport_movers.json` | a sweep file: handlers × forklifts × handling time on the transport demo, 5 replications |

---

## 3. Your first 15 minutes

This walkthrough uses `toy_line.json`. Each step names what to look at.

1. **Start the app:** `factsimod-ui scenarios/toy_line.json` and open http://localhost:8080.
   You see the floor in 3D with machines (coloured boxes), the IN dock where parts enter and the OUT dock
   where they leave. On the right is the side panel with the tabs *Layout*, *Process*, *Logistics*, *Run*
   and *Results*.
2. **Look around:** left-drag turns the view, right-drag moves it, the mouse wheel zooms, **F** fits the whole
   floor, the *2.5D / Top* button switches to a plan view.
3. **Click a machine.** The *Layout* tab now shows its properties: type, position, processing time, buffer
   size, breakdowns. Nothing needs changing yet.
4. **Open the *Process* tab** and read a product card: its *routing* is the list of steps, e.g.
   `SOURCE › CUT › SEW › SINK`. Each step names a machine *type*, not a machine; the program picks a free
   machine of that type during the run.
5. **Run:** press **R** (or the green *Run simulation* button in the header). A progress bar appears; a few seconds later
   the run is done.
6. **Watch:** press **Space**. Parts (small boxes, coloured by product) move from IN through the machines to
   OUT; workers walk to the machines. Each machine has a stack light: **green** = working, **amber** =
   idle / blocked / operator away, **red** = broken down. Drag the time slider to jump; click a part to follow it.
7. **Read the results:** open the *Results* tab. The tiles at the top give throughput, cycle time and WIP; the
   tables and charts below show each machine's utilisation and the waiting times. The machine with the
   highest utilisation and the longest queue in front of it is usually the bottleneck (the *OEE and
   bottleneck* table names it).
8. **Compare a change:** click *Pin as baseline*. Now double the processing speed of the bottleneck machine
   (halve its time) or add a second machine of that type (select it, **Ctrl+D**), and run again. Each tile now
   shows the difference to the baseline.
9. **Save:** **Ctrl+S**. Use *File ▸ Save as…* to keep the original and save the variant under a new name.

To start your own model use *File ▸ New*: it offers a blank model, a serial line, an assembly line and a line
with transport. A new or incomplete model shows a *Getting started* checklist above the *Layout* tab.

---

## 4. The screen

```mermaid
flowchart TD
    subgraph Header
      H1["File menu · file name (● = unsaved) · undo / redo · Tables"] --- H2["progress bar · Cancel · Run simulation · side panel · help"]
    end
    subgraph Left["Left: the 3D view"]
      T["toolbar: select V · machine M · WIP area A · wall W · conveyor B · measure D · zoom Z · fit F · labels L"]
      V["3D / 2.5D floor · warning button (red badge = number of problems)"]
      P["play bar: Space play/pause · slider with break bands · speed · live chips"]
    end
    subgraph Right["Right: side panel (drag its left edge to resize)"]
      L1["Layout – what is selected, floor, machines, walls, IN / OUT"]
      L2["Process – products & routings, assembly, machine types, arrivals, workers, shifts"]
      L3["Logistics – WIP areas, conveyors, vehicles & transport rules, supplies"]
      L4["Run – horizon, warm-up, seed, replications, model check"]
      L5["Results – tiles, tables, charts, download"]
    end
```

**Header.** The *File* menu (New, Open…, Save, Save as…; Import Excel / JSON as a new file, Export to Excel,
Download empty template, Excel format guide; Download results), undo / redo, *Tables* (edit processing
times, machines and arrival streams as spreadsheets), *Run simulation* (with a progress bar and *Cancel*
while it runs), a button to hide the side panel, and help. A dot next to the file name means
unsaved changes; the browser warns before you leave the page. Unsaved edits are also kept every minute in a
hidden autosave file and offered for recovery when you open the file again.

**3D view and toolbar.** Where you draw and arrange the layout (tools in §10). The warning button at its top
right opens the model check: click a line to jump to the object it is about.

**Play bar.** Under the view after a run: play / pause, the time slider (orange bands = breaks, grey bands =
off shift), playback speed, and *chips* with live counts – parts in the system, waiting, being moved, the fill
of each storage area, kit lanes at assembly machines, what each generator is making, amounts finished /
scrapped. A text line names machines that are waiting for something (ready parts, supplies, an empty output
place, a changeover). The palette button opens the colour legend.

**Machine look in the replay.**

| Sign | Meaning |
|---|---|
| Stack light green / amber / red | working / idle, blocked or operator away / broken down |
| Floor ring: none / indigo / grey | idle / changeover / off (break, shift end, maintenance) |
| Yellow-black stripe | the machine's front – where parts and workers arrive |
| Tower of small boxes | parts queued at the machine |
| See-through person or vehicle | on a break |

**Every edit can be undone** (**Ctrl+Z**, **Ctrl+Y**). Values are checked as you type: a value that breaks a
rule (e.g. low > high, a negative time) is shown in red under the field and not taken. An edit that would
make the model invalid (e.g. a product that is its own component) is refused with a sentence that explains why.

---

## 5. Building a model

A model is built from a few basic objects. Set them up in this order; each one only needs the ones above it.

| # | Object | What it is | Where to set it |
|---|---|---|---|
| 1 | **Floor** | width × height in metres, walls, IN and OUT docks | *Layout*; tools **W** (wall) |
| 2 | **Machine types** | a kind of machine (CUT, SEW …): size, height, colour | *Process ▸ Machine types* |
| 3 | **Machines** | one physical machine of a type, with its position and times | *Layout*; tool **M** |
| 4 | **Products and routings** | a part type and the ordered list of machine types it visits | *Process ▸ Products & routings* |
| 5 | **Arrivals** | how often, how many and where parts of a product enter | *Process ▸ Arrivals* |
| 6 | **Workers** (optional) | people with a skill needed at some steps | *Process ▸ Workers* |
| 7 | **Run settings** | how long to simulate, warm-up, random seed, replications | *Run* |

### 5.1 Floor, walls and docks

Set the floor size on the *Layout* tab. Draw walls with **W** (click two corners). Walls **really block**:
people, parts and vehicles walk around them on the shortest free path. A gap of at least 1 m is needed to be
sure it counts as a passage. If a wall cuts off a route the run needs, the run is refused and the error names
the wall (click it to select the wall).

IN (where parts enter, one per arrival stream) and OUT (where finished parts leave) are drawn as dock pads;
drag them where your goods-in and dispatch are.

### 5.2 Machines

Add a machine with **M** (pick the type next to the tools, click the floor) or copy one with **Ctrl+D**. The
important fields:

| Field | Meaning | Tip |
|---|---|---|
| *Processing time* | time per part; a distribution (§5.6) | *per-product times* if products differ |
| *Setup / changeover time* | added when the product changes | |
| *Parallel jobs* | parts the machine works on at once | 1 for most machines |
| *Input buffer* | parts allowed to wait at (or travel to) the machine | empty = unlimited; a small number makes upstream machines **blocked** when it is full |
| *Breakdowns* | mean time between failures and mean repair time | the job is finished first, unless *A failure interrupts the running job* is on |
| *Planned maintenance* | every *n* minutes, off for *m* minutes | |
| *Rotation* | 90° steps (**T**); the striped side is the front | parts and workers arrive at the front, so keep it free |

### 5.3 Products and routings

A product is a part type. Its **routing** is the list of steps; each step has a machine *type* and optionally
a worker *skill* (a worker with that skill must come to the machine). During the run the part chooses one of
the machines of that type in this order:

1. a machine it can actually get to (not walled off);
2. one whose buffer is not full;
3. one reached by a conveyor from where the part is;
4. the one with the least work;
5. the nearest one.

When a machine has finished a part but the next station is full, the part **stays on the machine** and the
machine is **blocked** – it cannot start the next part. This is how a slow machine holds back the ones before it.

Assembled products (several components → one part) and splits (one part → several) are set on the product
card as a bill of materials (BOM); see §6.4.

### 5.4 Arrivals

An arrival stream says: product, *time between arrivals* (a distribution), *quantity* (how many in total;
empty = no limit) and the IN position. For customer orders with due dates, see §6.11.

The model check warns when arrivals need more than 100 % of a machine type's capacity – then the queue in front
of it grows without end and the results are meaningless.

### 5.5 Workers

A worker pool has a skill, a count, a walking speed and a home position. Give a routing step the skill and a
worker walks to the machine for that step. *Extra skills / licences* let one pool do several jobs (e.g. also
drive a forklift). Workers only serve machines they can walk to from their home.

### 5.6 Times and distributions

Every time field takes either a fixed number or a distribution. You can type the short text directly; the
unit picker beside the field converts s / min / h (and d for long times). The model stores minutes.

| Text | Distribution | Use for |
|---|---|---|
| `4` or `4 min` | constant 4 | automatic machines |
| `3 - 5` | uniform between 3 and 5 | you only know the range |
| `3 / 4 / 6` | triangular: low / most likely / high | expert estimates – the most useful default |
| `exp 4` | exponential with mean 4 | time between random arrivals, time between failures |
| `4 ± 1` | normal, mean 4, std. dev. 1 (never below 0) | manual work with measured times |
| `logn 4 ± 1` | lognormal, mean 4, std. dev. 1 | repair times (mostly short, sometimes long) |

### 5.7 Run settings

| Setting | Meaning | Rule of thumb |
|---|---|---|
| *Horizon* | how long to simulate | at least several times the longest cycle you care about – often 1–4 weeks |
| *Warm-up* | starting period left out of the results, because the factory starts empty | long enough that the WIP chart is flat afterwards |
| *Seed* | start of the random numbers; same seed = same run | keep it fixed when comparing variants |
| *Replications* | number of runs with different seeds | 5–10 for a decision; results then show ± 95 % confidence intervals |

---

## 6. Adding detail: feature recipes

Every feature below is **off until you use it**; a scenario that does not use it is not affected. Each recipe says
*when* you need it, *how* to set it in the app, the Excel columns, and *where the result shows*. Field details
are in [scenario_schema.md](scenario_schema.md).

| Topic | Recipes |
|---|---|
| Space and storage | 6.1 storage (WIP) areas and conveyors · 6.2 pallet places · 6.3 minimum dwell and pick rules |
| Flow structure | 6.4 assembly and splitting · 6.5 rework and branching · 6.6 generator machines and campaigns |
| Material handling | 6.7 transfer batches and movers · 6.8 vehicles, drivers, priorities |
| Time and people | 6.9 shifts and breaks · 6.10 failures and planned maintenance |
| Demand | 6.11 orders with due dates |
| Quantities | 6.12 amounts (kg, m) and rate-based times · 6.13 scrap bins and recycling · 6.14 supplies / consumables |
| Money | 6.15 cost · 6.16 activity based cost |
| Data entry | 6.17 tables, paste from Excel, units, templates |

#### 6.1 Storage (WIP) areas and conveyors
*When:* parts wait on the floor in front of a machine, or move between two stations on a belt.
1. **WIP area:** tool **A**, click two corners in front of the machine(s) it feeds (the nearest free machine is
   linked; change it under *Logistics ▸ WIP areas*). *Capacity* limits how many parts fit; when it is full the
   machine before it is blocked.
2. **Conveyor:** tool **B**, click the start station (machine or IN), the bends, then the end station
   (machine or OUT). Parts on that leg ride the belt at belt speed; *capacity* limits parts on the belt.
3. Excel: `WipAreas`, `Conveyors`.
4. Results: *WIP areas* (average / max / share of time full), *Conveyors* (parts carried, ride time); live
   fill chips in the replay.

#### 6.2 Pallet places in a WIP area
*When:* parts wait on pallets of a known size, maybe stacked, in lanes with aisles – and you want the floor
space (m²) and how full the places are.
1. Draw the area in front of the machines it feeds and select it.
2. *Pallet places*: pallet x / y and gap, *Levels* (pallets on top of each other), *Lanes* along x or y, *Entry*
   (low / high end), *Aisle every n lanes* and its width. The line below shows lanes × places × levels, m² and
   m² per pallet. *Capacity = places that fit* (switch off to cap it lower).
3. Excel: `WipAreas` slot_w, slot_h, gap, levels, lane_dir, rotation, aisle_every, aisle_w, capacity.
4. Results: *WIP areas* table; the export adds m², floor places, place and level use.
The top pallet always leaves first; a vehicle that cannot stack (pallet truck) uses only empty floor places.

#### 6.3 Minimum dwell and pick rules
*When:* parts must rest a minimum time (cooling, drying) before the next step, lanes must not mix products or
origins, or picking follows lanes.
1. Select the WIP area ▸ *Dwell and picking*: *Min dwell [min]* (age counted from the finish at the previous
   station), *Pick rule* (FIFO; oldest ready; lane FIFO = flow lane; lane block = take from one end), *One lane
   holds* (any / product / origin station / origin + product), *Close lane after [min]* (lane block).
2. Excel: `WipAreas` min_dwell, pick_rule, lane_key, lane_close_after.
3. Replay: the area chip shows *ready n*; "waiting for ready parts" names a machine that has parts but none old
   enough. Results: *Dwell and picking* (age at pick, ready wait, **early picks** – should be 0 – mixed lanes,
   locked lanes, machine waits).

#### 6.4 Assembly and splitting (bill of materials)
*When:* several parts become one (6 panels + 1 label + 1 carton → 1 pack), or one part becomes several
(1 fabric roll → 6 panels).
1. *Process ▸ Products & routings ▸ Assembly*: add the assembled product and its components with quantities.
   Its first routing step is the assembly machine type.
2. The assembly machine starts only when a **kit** (one full set of components) is there. Each component waits
   in its own *kit lane*; *kit buffer* = room per lane in kits. A full lane blocks the machine feeding it.
3. *Output per kit* > 1 makes a **split**; *split by amount* (e.g. `m/5`) makes one part per 5 m, see §6.12.
4. A **purchased part** is a component with no routing: it arrives and goes straight to its assembly.
5. Excel: `BOM` sheet. Results: *Assembly* (kits, parts made, per component the average kit wait and how
   often it was the **limiting component** – the one that arrived last and so held the assembly back).
More detail: [assembly_design.md](assembly_design.md).

#### 6.5 Rework and branching
*When:* an inspection sends a share of the parts back (rework), or only some parts need an extra operation.
1. On a routing step, field *rework*: `step=share`, e.g. `1=0.05` (5 % go back to step 1 after this step) or
   `4=20%` (20 % jump ahead to step 4). Several targets: `1=0.05; 4=0.2`. The editor shows them as rows.
2. The rest goes to the next step. A part can loop several times.
3. Excel: `Routings.goto`. Results: *Rework and branching* (sent back / ahead, step → step, **first-pass
   yield**); the OEE quality of the inspecting machine drops by the rework share.

#### 6.6 Generator machines and campaigns
*When:* a machine produces continuously without input (it needs no parts from another station) and fills pallets that
must be taken away.
1. Select the machine ▸ *Generator*. Its *fill time* is the time per pallet (or a rate, see §6.12).
2. *Output places* = pallet places at its output incl. the one being filled (off = never blocked). With all
   full it stands **blocked** until a pallet is picked up – this is the number to watch when sizing transport.
3. *Campaign*: products in order, each for *hours*, *parts* or *from then on* (last item only); the plan
   repeats. The machine's setup time is the *changeover* at each switch. *Start offset* shifts the plan so lines
   do not all change at the same time.
4. The product's routing step 1 is the generator's type; it needs no arrivals.
5. Excel: `Machines` generator, output_slots, start_offset; `Campaigns` sheet.
6. Replay: output pallets beside the machine, generator chip (product · out n / places), indigo ring during
   changeover. Results: *Generators* (made, blocked, pick-up wait, changeovers).

#### 6.7 Transfer batches and movers
*When:* parts do not walk alone from machine to machine, but are collected and carried together – by the
machine's operator, a material handler or a forklift.
1. *Logistics ▸ Material handling*: add a mover pool (handler / forklift / pallet truck) with count, speed
   loaded / empty, parts per trip, load + unload time and home position.
2. Add a **transport rule** for a leg (from a machine or type to the next type): *batch* (parts collected
   before a trip), *max wait* (leave with a part batch after this time), who carries it with shares
   (e.g. `OPERATOR:60; FL:40`; `OPERATOR` = the machine's own operator, the machine stops meanwhile).
3. Without a rule a part moves on its own as soon as it is finished.
4. Excel: `Movers`, `Transport`.
5. Results: *Transport* – per leg the transport time, **wait for batch** and **wait for mover** (mean, p95,
   max); per mover loaded / empty / idle share. A high wait for mover means too few movers.
More detail: [material_handling.md](material_handling.md).

#### 6.8 Vehicles, drivers, task priority, aisle paths
*When:* forklifts / pallet trucks need a driver, some legs are more urgent, or vehicles drive only along aisles.
1. Add a *Forklift* or *Pallet truck*; set speed loaded / *Empty*, *Load+unload*, *Stack* time per upper-level
   pallet, *Can stack* (off = floor places only).
2. Drivers are people: in *Process ▸ Workers*, give a pool the licence as *Extra skills* (e.g. `forklift`),
   then set the vehicle's *Driver* to that skill. A vehicle runs only with a free driver; one driver can serve
   several vehicles and also do operations.
3. Transport rule *Priority* (higher first) and *Choose mover* (draw by share / first free vehicle); *Same
   priority*: oldest or nearest task first. With any of these, trips form one task queue.
4. *Diagonal paths* off = everyone moves along x / y only (aisle-like distances).
5. Excel: `Movers` kind, speed_empty, handling, stack_time, can_stack, driver_skill; `Workers` skills;
   `Transport` priority, mode; `Run` diagonal_moves, dispatch.
6. Results: *Transport* (movers with *No driver %*), *Transport tasks by priority* (wait avg / p95 / max),
   *People* (operations, driving, walk to vehicle).

#### 6.9 Shifts and breaks
*When:* people, vehicles or machines work in shifts with breaks.
1. *Process ▸ Shifts & breaks*: add a calendar. *Shifts* as rows of clock times (an end before the start runs
   into the next day; none = all day), *Breaks* (start and minutes, every working day), *Working days / week*
   (from Monday; time 0 of the run = Monday 00:00), *Staggered breaks* (the k-th member takes each break
   k × its length later, so not everybody stops at once). The card shows hours per week.
2. Choose it as *Working time* on a worker pool, a mover pool or a machine (none = always available).
3. At a break nobody starts a new task; the task in hand is finished first, then the break runs its full length.
4. Excel: `Calendars` sheet (shifts `06:00-14:00; 22:00-06:00`, breaks `10:00/15`); `calendar` column in
   Machines, Workers, Movers.
5. Replay: bands under the slider, grey ring on machines that are off, see-through people / vehicles. Results:
   availability columns (machines, movers, people) and *Breaks* (parts waiting at break start and end, and the
   **recovery time** until the queues are back to normal).

#### 6.10 Failures and planned maintenance
1. Machine ▸ *Breakdowns*: mean time between failures and repair time (distributions). Normally the running
   job is finished first; with *A failure interrupts the running job* it stops at once and goes on after the
   repair.
2. *Planned maintenance*: every *Every* minutes the machine is taken off for *Takes* minutes once its running
   job is done. The replay shows it as off; it is not counted as planned time for OEE.
3. Excel: `Machines` mtbf, mttr, preempt, pm_every, pm_time.
4. Results: downtime per machine; *OEE* availability.

#### 6.11 Orders with due dates
*When:* demand is a list of orders (quantity, release, due) rather than a steady stream.
1. *Process ▸ Arrivals*: one stream per order line with *Quantity*, *Order id*, *Release* and *Due* (time from
   the run start). Time between arrivals `0` releases all parts at once. Lines with the same order id form one
   order (several products).
2. Excel: `Arrivals` order, start, due (one row per order line).
3. Results: *Orders* (done at, lead time, lateness, on-time share). An order whose parts go into an assembly
   follows into the assembled parts.

#### 6.12 Amounts (kg, m) and rate-based times
*When:* output is counted in kg / m as well as pieces, or a machine works at a rate (kg/h, m/min).
1. *Process ▸ Products ▸ Amounts per part*, e.g. `kg=40; m=12` (amounts per part, not ratios like kg/m).
2. Machine ▸ *Time basis* `rate: m per minute`: the time fields now hold the rate; a 12 m part at
   4 m/min takes 3 min. Every product on that machine needs that amount (otherwise the run is refused).
3. Routing step *scrap %*: that share of every amount of the part is lost at the step.
4. Assembly ▸ *split by amount* `m/5`: one part per 5 m of the kit, the last one takes the rest.
5. Excel: `Products` attrs, `Machines` rate_attr, `Routings` scrap_rate, `BOM` output_per.
6. Results: *Output in amounts* (output, per hour, scrap, scrap %, in system, by product) with the balance check
   *made = output + scrap + in system ✓*.

#### 6.13 Scrap bins and recycling
*When:* scrap is collected in bins that a forklift takes to a scrap processing station.
1. Make a product for full bins (e.g. `SCRAP`, no arrivals) whose routing is the scrap processing station (a normal machine,
   often with a rate in kg) and set its *Leaves at* to a collection area or machine.
2. On each machine that makes scrap: *Scrap bin* on, *Full at* `kg/50`, *Full bin becomes* `SCRAP`;
   optionally *Scrap at each setup / changeover* `kg=2`.
3. Add transport rules for the bins (machine → processing station type, processing station → `SINK`); vehicles, drivers and
   priorities work as for any leg.
4. Excel: `Machines` scrap_bin, scrap_product, setup_scrap; `Products` sink.
5. Results: *Scrap by machine*, the bins table (full bins, per hour, recycled, still in the bin), processing station
   utilisation, the bin legs in *Transport*. Full bins are not counted as throughput.

#### 6.14 Supplies / consumables
*When:* a machine uses up material (labels, glue, cores, tape) that has to be brought from a depot.
1. *Logistics ▸ Supplies ▸ New supply*: item and machine. *Use* per part or per amount (e.g. per m),
   *Delivery* (amount per trip), *Reorder at*, and the depot x / y (drawn as a brown pad).
2. *Rule* adds a transport rule for the item (choose the vehicle there); without a rule the delivery moves on
   its own.
3. Each job takes its use at start; when stock + on order falls to the reorder point a delivery is ordered; a
   job waits while stock is short (**stock-out**).
4. Excel: `Supplies` sheet; `Transport.start` = the item.
5. Replay: "waiting for supplies". Results: *Supplies* (deliveries by vehicle, use, stock-out time / %, count,
   order → delivered time, stock at the end).

#### 6.15 Cost
Set *Cost / h* on machine types, worker pools and mover pools (charged per available hour – breaks and
maintenance are free), *Cost per part* on products entering the system (material), and *WIP cost / part·h* on
the *Run* tab (the cost of parts waiting). Results show total cost, cost per part and the split (machines,
people, vehicles, material, WIP holding).

#### 6.16 Activity based cost (ABC)
Computed whenever a cost is set. *Results ▸ Activity based cost* shows, per product (and per order), the unit
cost of parts finished after warm-up, split by activity, next to the average cost per part:
1. Every minute of a resource that a part used is charged at that resource's rate: machine steps (*process*;
   setup minutes of a product change as *setup*; a repeated step as *rework*), the worker at the machine
   (*labour*), the vehicle and driver of its trips incl. loading (*transport*, shared over the parts on the
   trip). *Material* = the product's cost. Assembled parts carry their components' costs.
2. Empty drives and walks are charged to the next job of that vehicle / worker.
3. Idle and off time is **not** charged to products: the difference to the average cost per part is unused
   capacity (shown once as *reached no part*). Waiting cost is shown beside the ABC cost, not in it.
4. Excel results: sheet *ABC*.

#### 6.17 Entering data quickly
1. **Tables** (header button): processing times as a product × machine table, machines and arrival streams as
   rows; filter / sort in the headers. A cell takes the same short texts as §5.6. *Paste from Excel*: a block
   with machine ids in the first row and products (or `all`) in the first column.
2. **Product card:** each routing step shows its time on the machines of that type (click to edit); the copy
   button duplicates a product with its routing, times and arrival streams.
3. **Excel** for large models, see §8.

---

## 7. Reading the results

The *Results* tab is filled after a run. Only the time **after warm-up** is counted. Each feature adds its own
table only when the model uses it. *File ▸ Download results* (also on the *Results* tab) saves everything – KPIs, machine figures, all tables,
the WIP series and the event log – as `<scenario>_<date-time>_results.xlsx` with an *Info* sheet (settings,
program version, scenario fingerprint) so you can always trace which model produced it.

### 7.1 The main figures

| Figure | What it tells you | How to read it |
|---|---|---|
| **Throughput** (total, per hour, per product) | finished parts that left the system | the output; compare with demand |
| **Cycle time** | average time from arrival to exit (for assemblies: from the first component) | long cycle time with low utilisation = parts wait for transport, batches or blocked machines |
| **WIP** (average, max, end) | parts in the system | **WIP that keeps rising** over the run means more comes in than the line can make – the model is overloaded |
| **Utilisation** | share of time a machine works | above ~85–90 % the machine is a bottleneck candidate and queues grow fast |
| **Blocked** | share of time a finished part could not leave | the problem is *after* this machine: next machine too slow, buffer or storage area too small, transport too slow |
| **Down / off / away** | broken, off shift or break, operator carrying | lost capacity |
| **Wait (queue)** per machine | average time parts wait before a machine | the longest waits are in front of the bottleneck |
| **OEE** | availability × performance × quality per machine | low availability = failures / changeovers; low quality = scrap / rework |
| **Bottleneck** | which machine limited the line, and for what share of the time (*sole* = alone, *shifting* = handing over) | improve the main bottleneck first; improving others changes little |
| **Transport waits** | wait for batch / wait for mover per leg (mean, p95, max) | high wait for mover = too few vehicles or drivers |
| **Storage areas** | average, max, p95 fill, share of time full | full often = the area is too small, or picking is too slow |

### 7.2 One run or many?

One run is one possible week. With *Replications* > 1 the tiles show **mean ± 95 % confidence interval**:
the true long-run value lies in this range with 95 % confidence. Two variants are clearly different only when
their ranges do not overlap. If the range is too wide, add replications or lengthen the horizon.

### 7.3 Comparing variants

1. Run the current model, click *Pin as baseline*.
2. Change one thing, run again: every tile shows the difference to the baseline.
3. Keep the seed fixed so the difference comes from your change, not from other random numbers.
For many variants at once use the sweep tool (§9.4).

### 7.4 Charts

*Utilisation* (busy / blocked / down per machine), *Waits* (mean queue wait per machine), *Gantt* (each
machine's timeline), *WIP over time* (in system, in process, per area). Use the WIP chart to check the
warm-up: after the warm-up the curve should move around a flat level, not still climb.

The full list of result keys (also used in sweep criteria) is in [Appendix A](#appendix-a--result-keys-kpis).

---

## 8. Working with Excel

Excel is the easiest way to enter a large model or to hand data to someone without the app.

1. *File ▸ Download empty template* gives a workbook with a filled-in example. *File ▸ Export to Excel*
   gives the model you have open. *File ▸ Excel format guide* shows the same column list in the app.
2. The **Guide** sheet lists every sheet and column. **Orange** headers are required, **blue** optional. Hover
   a header to see what it means.
3. Edit the sheets: Layout, MachineTypes, Machines, Calendars, Campaigns, ProcessTimes, Products, Routings,
   BOM, Workers, Supplies, Arrivals, Run, Movers, Transport, Obstacles, WipAreas, Conveyors. Text cells use the
   same short forms as the app:

   | Cell | Example |
   |---|---|
   | shifts | `06:00-14:00; 22:00-06:00` |
   | breaks (start/minutes) | `10:00/15; 12:00/30` |
   | amounts per part | `kg=40; m=12` |
   | split / bin size | `m/5`, `kg/50` |
   | mover shares | `OPERATOR:60; FL:40` |
   | rework | `1=0.05; 4=20%` |

4. *File ▸ Import Excel / JSON…*: the workbook opens as a **new, unsaved file** – the open file
   is never overwritten. A missing optional sheet keeps the current values. If something is wrong, every
   problem is listed with sheet, row and column, and nothing is imported.

---

## 9. Experiments

### 9.1 Replications in the app
Set *Replications* on the *Run* tab (§7.2).

### 9.2 Runs without the app
`factsimod-run scenario.json --reps N --out outputs/` runs N replications without the browser. It writes
`outputs/eventlog.csv` (first replication) and `outputs/kpis.json` (one KPI set per replication). Excel
models are run by importing them first, or with the sweep tool.

### 9.3 From Python

```python
from factsimod.scenario.models import Scenario
from factsimod.engine.core import simulate
from factsimod.analytics.kpi import kpis, replicate

sc = Scenario.load("scenarios/assembly_line.json")
print(kpis(simulate(sc))["throughput"])
print(replicate(sc, 10)["throughput"])          # (mean, 95 % CI half-width)
```

### 9.4 Parameter sweeps – "what is the cheapest setup that works?"
`factsimod-sweep scenario.(json|xlsx) sweep.json [--reps N] [--jobs J] [--out DIR] [--csv]` runs **every
combination** of the values you list, each with N replications (same seeds for every combination, on all CPU
cores), checks your **acceptance criteria** on the replication means and names the **cheapest combination**
that meets them. Example (illustrative; a runnable file is `scenarios/sweeps/transport_movers.json`):

```json
{"grid": {"movers.FL.count": [1, 2, 3], "movers.PT.count": "0..4", "workers.DRV.count": [1, 2, 3]},
 "reps": 10,
 "criteria": ["machine_blocked.* == 0", "transport.legs.*.wait_mover_p95 < 30", "wip_areas.*.early_picks == 0"],
 "cost": {"movers.FL.count": 100, "movers.PT.count": 30, "workers.DRV.count": 50},
 "kpis": ["transport.total_min"]}
```

Read it as: *try 1–3 forklifts, 0–4 pallet trucks and 1–3 drivers (3 × 5 × 3 = 45 combinations × 10 runs);
accept a combination only if no machine is ever blocked, the 95th-percentile wait for a mover is under 30 min
on every leg and no part is picked early; a forklift costs 100, a pallet truck 30, a driver 50.*

- **grid** – what to vary. A path into the scenario with dots; in a list, a part picks the element by its
  `id` (a supply by `item`), by index, or `*` for all. `"a..b"` = whole numbers a to b. `count` 0 removes a
  mover or worker pool. A combination the model check refuses is listed with its error and not run.
- **criteria** – `<result key> <comparison> <number>` (keys from Appendix A, joined by dots; `*` / `?` match
  any name; every matched value must pass; no match = fails).
- **cost** – cost per unit of each grid parameter (default 1). Best = cheapest feasible; ties go to higher
  throughput.
- **Output** – `sweep.xlsx` (*Decision*: one row per combination with cost, feasible, each criterion's worst
  value and pass, KPI mean ± 95 % CI; *Runs*; *KPIs*; *Spec*), `sweep_chart.html` (cost vs throughput,
  feasible / failing / best), `decision.csv` with `--csv`.

---

## 10. Mouse, tools and keyboard

| Action | How |
|---|---|
| Select / add to selection | click / **Shift+click** (also in the machine list); **Ctrl+A** all machines; **Esc** clears |
| Move | drag (snaps to the grid; the whole selection moves); arrow keys 0.5 m, Shift+arrow 2 m |
| Rotate a machine | **T** or the ⟲ ⟳ buttons; 90° steps; the yellow / black stripe marks the front |
| Copy / paste / duplicate | **Ctrl+C**, **Ctrl+V** (or *Paste here* in the floor menu), **Ctrl+D** |
| Delete | **Del** / Backspace (a machine also removes its belts and the rules that start at it) |
| Align / distribute | select several objects, buttons on the *Layout* tab |
| Context menu | right click (without dragging) on an object or the floor |
| Place machines | **M**, pick the type next to the tools, click the floor (stays on until Esc) |
| WIP area / wall | **A** / **W**, click two corners |
| Conveyor | **B**, click start station, bends, end station |
| Measure | **D**, click two points: straight and walking distance, and the time at part speed |
| View | left-drag orbit, right-drag pan, wheel zooms to the cursor, **Z** zoom to an area, **F** fit, **L** labels, 2.5D / Top |
| Files / history | **Ctrl+S** save, **Ctrl+Z** undo, **Ctrl+Y** or Ctrl+Shift+Z redo |
| Simulation | **R** run, **Space** play / pause, **Home** rewind |

---

## 11. Troubleshooting

The model check (warning button on the view, list on the *Run* tab) shows **errors** (the run is refused)
first, then **warnings** (the run works but may not be what you meant). Click a line to go to the object.

| Message / symptom | Cause | What to do |
|---|---|---|
| *… cut off by wall …* / route error naming a wall | a wall or a row of machines closes the only way | open a gap of at least 1 m, or move the wall |
| *The front (access side) of M is blocked* | something stands right in front of the machine | rotate (**T**) or move it |
| *No part can reach M – it stays idle* | the machine is walled off or no routing uses its type | check walls and routings; delete it if not needed |
| *the arrivals need about N % of its machines* | more parts arrive than the machines can process | add machines, shorten times or reduce arrivals; above 100 % WIP grows without end |
| *WIP area … feeds no machine* | the area is not linked | link it under *Logistics ▸ WIP areas* or draw it closer to the machine |
| *Transport rule … matches no leg* | the rule's from / to does not occur in any routing | correct the stations or delete the rule |
| *batch is larger than the room in front of …* | a batch can never fit into the next buffer / area | lower the batch or enlarge the buffer |
| *Calendar … has no working time* / *break never inside a shift* | shift and break times do not fit | correct the clock times |
| a rate machine's product lacks the amount | *Time basis* is a rate but the product has no amount | add *Amounts per part* to the product |
| Throughput is 0 | warm-up ≥ horizon, no arrivals, or parts never finish | check *Run* settings and the flow line of each product |
| WIP keeps climbing | the line is overloaded | find the bottleneck (§7.1) |
| Nothing moves in the replay | no run yet, or the run was cancelled | press **R**, then **Space** |
| The 3D view stays empty | the browser has no WebGL | use a current Chrome / Firefox / Edge |
| `factsimod-ui` is not found | the package is not installed in the active environment | `pip install -e .`, or use `PYTHONPATH=src python -m factsimod.ui.app …` (§2) |

---

## 12. Glossary

| Term | Meaning |
|---|---|
| **Scenario** | one complete model of a factory variant, stored as a JSON file (or an Excel workbook) |
| **Routing** | ordered list of steps (machine type + optional worker skill) a product goes through |
| **Access point / front** | spot in front of a machine where parts and workers arrive (striped side) |
| **Input buffer** | parts allowed to wait for (or travel to) a machine; when it is full, the machine before is **blocked** |
| **Blocked** | a machine has finished a part but cannot pass it on, so it cannot start the next one |
| **Starved / idle** | a machine has nothing to work on |
| **WIP** | work in progress – parts inside the system; also a floor zone (WIP area) where parts wait |
| **Conveyor** | belt between two stations; parts on that leg ride it |
| **BOM / assembled product** | product made from components (e.g. 6 × PANEL + 1 × LABEL); its first step is the assembly |
| **Kit / kit lane** | one complete set of components for one assembly / the waiting lane of one component at the assembly machine |
| **Split** | one kit creates several parts (1 fabric → 6 panels) |
| **Purchased part** | product with no routing: it arrives and goes straight to its assembly |
| **Limiting component** | the component that arrived last and so completed the kit – it shows which feeder holds the assembly back |
| **Transfer batch** | parts collected beside a machine and moved together |
| **Mover** | who carries a batch: the part itself (`SELF`), the machine's operator (`OPERATOR`, the machine stops) or a handler / forklift pool |
| **Wait for batch / mover** | time on the pile until the batch is complete / until someone picks it up |
| **Pallet place / level / lane** | a WIP area is a grid of pallet places in lanes; `levels` pallets can stand on one place (top leaves first) |
| **Min dwell / ready** | a part may leave its WIP area only once it is old enough (*ready*) |
| **Pick rule / lane key** | which ready part a machine takes, and what one lane may hold |
| **Generator / output place / campaign** | a machine that makes parts without input onto its output places, following a repeating product plan; a product switch is a *changeover* |
| **Task queue / driver** | with drivers or priorities, trips wait in one queue; a vehicle with a driver skill needs a free worker with that skill |
| **Calendar / off** | shifts and breaks; while *off* nothing new is started (the task in hand is finished first) |
| **Amount / rate machine** | quantities a part carries (kg, m …); a rate machine's time is amount ÷ rate |
| **Scrap rate / scrap bin** | share of a part's amounts lost at a step; a bin collects a machine's scrap and leaves as a part when full |
| **Exit station** | machine or WIP area where a product leaves the system instead of OUT |
| **Supply / reorder point / stock-out** | consumable a machine uses up; a delivery is ordered at the reorder point; a job waiting for it is a stock-out |
| **Distribution** | a description of a varying time (fixed, uniform, triangular, exponential, normal, lognormal) |
| **Horizon / warm-up** | simulated length / starting period left out of the results |
| **Replication / seed** | repeat run with other random numbers / the number that fixes them |
| **Confidence interval (95 %)** | range that holds the true long-run value with 95 % confidence |
| **OEE** | overall equipment effectiveness = availability × performance × quality |
| **Bottleneck** | the machine that limits the output of the line |
| **First-pass yield** | share of parts that pass without rework |
| **Sweep / criterion** | many runs over a parameter grid / a result condition each combination must meet |

---

# Part II – Developer reference

This part is for changing the program. Read the architecture (section 13) and the event-log
specification ([event_log_spec.md](event_log_spec.md)) before any change.

## 13. Architecture

The program has five layers. Each layer only uses the layers above it, and the **event log**
is the only thing the simulation passes to the viewer.

```mermaid
flowchart LR
    A["scenario<br/>models.py · excel_io.py<br/>(what the factory is)"] --> B["layout<br/>paths.py · validate.py<br/>(where things are, how to walk)"]
    B --> C["engine<br/>core.py · eventlog.py<br/>(SimPy simulation)"]
    C -- "event log" --> D["analytics<br/>kpi.py<br/>(numbers)"]
    C -- "event log" --> E["ui<br/>app.py + tab / tool modules · replay.py<br/>scene_view.py · charts.py · panels.py"]
    D --> E
```

| Layer | Responsibility | Never does |
|---|---|---|
| scenario | Data model, validation, JSON and Excel I/O | simulation, drawing |
| layout | Walkable grid, shortest paths, layout warnings | time, randomness |
| engine | Runs the SimPy model, writes the event log | colours, pixels, KPIs |
| analytics | KPIs computed **only** from the event log | reading engine internals |
| ui | Editing, replay animation, charts, files | simulation logic |

### Folder structure

```
factsimod/
├── src/factsimod/
│   ├── scenario/   models.py (pydantic schema)   excel_io.py (Excel format, import/export, template)
│   │               edit.py (renames / deletes that keep references consistent, unique ids)
│   ├── layout/     paths.py (grid + A* paths)    validate.py (warnings with object references)
│   │               geometry.py (machine footprint, front / access side, rotation)
│   ├── engine/     core.py (SimPy model)         eventlog.py (event contract)
│   ├── analytics/  kpi.py (KPIs, replications)   sweep.py (parameter sweeps)
│   ├── ui/         app.py (FactsimodApp: page, state, undo, keyboard)   scene_view.py (3D drawing)
│   │               tools.py (view tools, drag, context menu)    filemenu.py (files, Excel, help)
│   │               tab_layout.py · tab_process.py · tab_logistics.py · tab_run.py (side tabs)
│   │               playback.py (play bar)   replay.py (log → tracks)   history.py (undo / redo)
│   │               files.py (scenario folder, safe names)   charts.py (Plotly)   panels.py (widgets)
│   └── cli.py      headless runner
├── scenarios/      demo scenario JSON files
├── tests/          pytest suite
└── docs/           this file and the design notes
```

## 14. What happens on *Run simulation*

```mermaid
sequenceDiagram
    participant UI as app.py (FactsimodApp)
    participant V as validate.py
    participant P as paths.py
    participant E as core.py (Model)
    participant L as EventLog
    participant K as kpi.py
    participant R as replay.py
    participant S as scene_view.py
    UI->>V: validate_layout(sc)  (warnings and errors with object refs, shown live; an error stops the run)
    UI->>E: run.io_bound(simulate, copy of sc, progress)  (background thread; progress may raise Cancelled)
    E->>P: PathService(sc)  build grid, free regions, A* paths
    E->>V: validate_routes(sc)  (a route cut off by a wall raises RouteError)
    E->>E: SimPy processes run to the horizon
    E->>L: log(arrive, move, queue, start, finish, kit_in, consume, exit ...)
    E-->>UI: SimResult(log, scenario, horizon)
    UI->>R: Replay(res)  tracks, states, WIP step functions
    UI->>K: kpis(res)  (+ one simulate per extra replication, then summarize_runs)
    UI->>UI: show_results(), charts
    loop every 50 ms while playing
        UI->>S: render(replay, t)
        S->>R: position(), machine_state(), queue_len(), area_count()
        UI->>R: wip_breakdown(), kit_status()
    end
```

## 15. Life of a part inside the engine

```mermaid
flowchart TD
    A["source(): part arrives<br/>event arrive"] --> B["_reserve_next(step 0)<br/>(wait at source while the next buffer / area / lane is full)"]
    B --> C{Next station?}
    C -- "machine (routing step k)" --> D["_travel(): walk, or ride a conveyor<br/>event move (with path)"]
    D --> D2{WIP area for this machine?}
    D2 -- yes --> D3["park on a slot<br/>event area_in"]
    D2 -- no --> Q
    D3 --> Q["event queue → wait for the machine"]
    Q --> G["machine free: area_out, walk in;<br/>call worker if a skill is needed"]
    G --> H["process: setup + processing time<br/>events start / finish"]
    H --> T{Transport rule<br/>for this leg?}
    T -- no --> I["_reserve_blocking(step k+1)<br/>machine blocked while the next station is full<br/>event blocked"]
    T -- yes --> M["_managed_leg(): leave the machine, wait on the pile<br/>event pile_in"]
    M --> M2["_dispatch(): batch complete or max_wait<br/>_carry(): reserve next station, pick a mover"]
    M2 --> M3["_trip(): operator (machine away) / handler / forklift<br/>walk empty, load, carry, unload<br/>events pickup, move, drop"]
    M3 --> C
    I --> C
    C -- "assembly kit<br/>(last step of a component)" --> K["_deliver(): travel, park<br/>event kit_in"]
    K --> K2["assembler(): kit complete →<br/>assemble(): event consume for each component,<br/>event arrive for the new part(s)"]
    K2 --> H2["process the new part(s) on the assembly machine"]
    H2 --> I2["new part continues at routing step 2"] --> C
    C -- "none (finished)" --> Z["_travel() to the sink<br/>event exit"]
```

The rules that decide where a part goes:

* **Choosing a machine** (`_choose`): from the machines of the required type, pick in this order:
  0. a machine the part can actually get to (same floor region, or joined by a belt) - a machine
     closed in by walls is never chosen and stays idle;
  1. a machine that is not full;
  2. a machine reached by a conveyor from where the part is now;
  3. the machine with the lowest load;
  4. the machine at the shortest walking distance.
* **Blocking after service:** a finished part keeps its machine until the next station has room. That station can be a machine buffer, a WIP area slot or a kit lane.
* **Transport rules** (`TransportRule`) replace "each part moves alone" on a leg with a transfer batch and a mover mix. The details are in [material_handling.md](material_handling.md); the user view is in §6.7–6.8.
* **Walls really block.** Before a run, `validate_routes` follows every product from its sources step by
  step. If a wall (or a row of machines) leaves a station with no way on, if no worker with the needed
  skill can walk to a machine parts reach, if a mover pool cannot get to its pile, or a WIP area is cut
  off from its machine, the run is refused with an error that names the wall (click it to select the
  wall). Workers are only sent to machines in their home's region. A gap must be at least two grid
  cells (1 m at the default 0.5 m cell) to be sure to count as a passage.
* **Breakdowns** (`breakdowns`) wait for the current job to finish, then take the whole machine for the repair time. With `Machine.preempt` the failure interrupts the job at once and the job resumes after the repair. Planned maintenance (`pm_every`, `pm_time`) waits for the running job, like a non-preemptive failure.

## 16. Module reference

`_name` = internal helper (not meant to be called from other modules).

### 16.1 `factsimod.scenario.models` – data model

All classes are pydantic models. Every field has a default, so a JSON file only needs the fields it uses.

| Class / function | Purpose |
|---|---|
| `Dist(kind, a, b, c)` | Random variable: `const`, `exp`, `uniform`, `tri`, `normal`, `lognormal`. Parameters are checked on load. |
| `Dist.sample(rng)` | Draws one value (normal is truncated at 0). |
| `Dist.mean()` | Expected value (used for supply-rate checks). |
| `Rect(x, y, w, h)` | Obstacle / wall rectangle (lower-left corner). |
| `WipArea(id, x, y, w, h, capacity, machines, color, slot_w, slot_h, gap, levels, lane_dir, aisle_every, aisle_w, rotation, min_dwell, pick_rule, lane_key, lane_close_after)` | Staging zone in front of machines: pallet places in lanes, dwell and pick rules. `ruled` = rules in use. |
| `WipArea.places()` / `floor_places()` / `grid()` / `room()` | Pallet places (lane, pos, level), floor places, lanes × depth, places × levels that fit. |
| `WipArea.size()` | Capacity: `capacity` if set, otherwise the places that fit. |
| `Conveyor(id, start, end, speed, capacity, points, width)` | Belt between two stations (machine id, `SOURCE`, `SINK`). |
| `Layout(width, height, cell, obstacles, wip_areas, conveyors)` | Floor size (m), path grid size and floor objects. |
| `MachineType(id, w, h, color, height)` | Footprint and look shared by machines of one type. |
| `Machine(id, type, x, y, process_time, default_time, setup_time, mtbf, mttr, capacity, queue_capacity, generator, output_slots, campaign, start_offset, calendar, rate_attr, scrap_bin, scrap_product, setup_scrap)` | One physical machine; generator, working time, rate basis, scrap bin. |
| `Machine.time_for(product)` | Processing time (or rate) for a product: per-product value if set, otherwise the default. `bin_size` = parsed `scrap_bin`. |
| `CampaignItem(product, duration, count)` | One item of a generator's repeating product plan. |
| `Calendar(id, shifts, breaks, days, stagger)` | Shifts and breaks; `on_intervals`, `off_intervals(horizon, k)`, `available`. Text helpers `shifts_from_text` / `_to_text`, `breaks_from_text` / `_to_text`. |
| `WorkerPool(id, skill, count, speed, home_x, home_y, skills, calendar)` | Group of workers with one skill plus extra skills / licences (`all_skills`). |
| `Operation(machine_type, skill, scrap_rate)` | One routing step; `scrap_rate` = share of the amounts lost. |
| `Product(id, routing, color, components, output_qty, kit_buffer, attrs, output_per, sink)` | A part type. With `components` it is **assembled** (see the glossary, §12). `attrs` = amounts per part, `output_per` = split by amount (`split`), `sink` = exit station. Text helpers `attrs_from_text` / `attrs_to_text`. |
| `Product.assembled` | True if the product has a bill of materials. |
| `MoverPool(id, kind, count, speed, capacity, home_x, home_y, speed_empty, handling, stack_time, can_stack, driver_skill, calendar)` | Handlers, forklifts or pallet trucks that carry batches (drivers, stacking). |
| `TransportRule(start, end, batch, max_wait, movers, handling, time, priority, mode)` | How parts travel on a leg: transfer batch and who moves it (shares of `SELF`, `OPERATOR`, pool ids). `managed` = it changes anything; `tasked` = priority / first free. `start` may also be a supply item. |
| `Supply(item, machine, use_per, use_attr, unit_qty, reorder_point, initial, source_x, source_y)` | A consumable of one machine and its depot; `start_stock`. |
| `Scenario.transport_rule(frm, to_type)` | Most specific rule for a leg. |
| `Arrival(product, interarrival, quantity, source_x, source_y)` | How parts enter the system. |
| `RunSettings(horizon, warmup, seed, replications, part_speed, operator_speed, sink_x, sink_y, diagonal_moves, dispatch)` | Simulation settings (minutes, m/min). |
| `Scenario` | Whole model. Validation checks unknown types, skills, products, WIP-area machines and conveyor stations, plus the BOM rules (`_check_bom`). |
| `Scenario.parent_of(pid)` | The assembled product that uses `pid` as a component. |
| `Scenario.uses_tasks`, `calendar(cid)`, `generator_products(m)`, `bin_machines(pid)` | Task queue on?, calendar lookup, products a generator makes, machines whose full bins become `pid`. |
| `Scenario.attr_names(pid)`, `amounts_of(pid)`, `mean_time(m, pid)`, `kits_out(p)` | Amount names a product carries, typical amounts per part, mean minutes per part (rate machines too), parts per kit. |
| `Scenario.area_for(mid)` | WIP area feeding a machine. |
| `Scenario.machine_type(tid)` | Look up a machine type. |
| `Scenario.save(path)` / `Scenario.load(path)` | JSON file I/O. |

### 16.2 `factsimod.scenario.excel_io` – Excel format and round trip

| Name | Purpose |
|---|---|
| `FORMAT` | **Single definition** of every sheet: required?, purpose, columns (`Col(name, required, kind, unit, desc)`). Used for export, the template, the Guide sheet, the format dialog and import checks. |
| `ExcelFormatError` | Import error whose message names sheet, row and column. |
| `format_rows()` | Flat list of every sheet/column (Guide sheet and app dialog). |
| `export_excel(sc, path)` | Writes the scenario as a styled workbook with a Guide sheet. |
| `template_scenario()` | Small worked example that uses every sheet (incl. a BOM). |
| `write_template(path)` | Writes `template_scenario()` to Excel. |
| `import_excel(path, base)` | Reads a workbook. Missing optional sheets are taken from `base`. Builds products from Routings + BOM + Products + Arrivals. |
| `main()` | `factsimod-template` CLI. |
| `_frames`, `_style` | Build one DataFrame per sheet; colour headers, add comments and dropdowns. |
| `_read`, `_rows`, `_each` | Load the workbook; check required columns and cells; wrap row errors. |
| `_d2cols`, `_cols2d` | `Dist` ↔ `<prefix>_kind/_a/_b/_c` columns. |
| `_pts2str`, `_str2pts`, `_list`, `_int`, `_num`, `_txt`, `_nan`, `_dist_cols` | Cell conversion helpers. |

### 16.3 `factsimod.layout.paths` – walking grid and paths

| Name | Purpose |
|---|---|
| `PathService(sc)` | Builds a grid of `cell`-sized squares. Machines and obstacles block cells. Diagonal steps are allowed only when they cut no corner. |
| `to_cell(x, y)` / `to_xy(cell)` | Metres ↔ grid cell (nearest free cell if blocked). |
| `region` / `region_of(p)` | Connected free floor regions (walls and machines can cut the floor in parts). |
| `reachable(a, b)` | Do a and b share a region (is there any path)? |
| `blockers(a, b)` | Walls (first) and machines bordering both regions - the objects that close the way. |
| `owners` | `(ref, cells)` of every wall and machine, used by `blockers`. |
| `is_free(x, y)` | Is this point on a free cell? |
| `access_point(mid)` | Point just in front of a machine (its *front* side, south at rotation 0) where parts and workers arrive. |
| `station_point(station, near)` | Access point, sink, or the source nearest to `near`. |
| `conveyor_points(c)` | Belt polyline (given points or start → end). |
| `pile_point(station, near)` | Where finished parts are collected beside a machine before transport: front-right corner, else front-left or further out in front when a wall or machine stands there. |
| `distance(a, b)` | Shortest walking distance (A*, cached). |
| `path(a, b)` | Obstacle-free polyline from a to b (A* + smoothing, cached). |
| `clear_line(p, q)` | Does a straight segment keep clear of blocked cells (with a margin)? |
| `_smooth(pts)` | String-pulling: replaces grid zig-zags by straight legs. |
| `polyline_length(pts)` | Length of a polyline. |

### 16.3b `factsimod.layout.geometry` – footprint and rotation

| Name | Purpose |
|---|---|
| `footprint(type, m)` | Width and depth the (rotated) machine covers on the floor (`w`/`h` swap at 90° / 270°). |
| `machine_rect(sc, m)` | `(x0, y0, x1, y1)` of the blocked floor area - used by paths, validation and the viewer. |
| `front(m)`, `right(m)` | Unit vectors of the access side and the machine's right-hand side. |
| `local_to_floor(m, lx, ly)` | Machine-local point → floor coordinates. |
| `snap_rotation(deg)` | Nearest multiple of 90° in [0, 360). |

### 16.4 `factsimod.layout.validate` – warnings and errors

Every finding is an `Issue`: a normal string with a `.ref = (kind, key)` telling the UI which object it is about
(`machine`, `area`, `obstacle`, `conveyor`, `source`, `sink`, `product`, `rule`, `mover`) and a `.level`:
`"warning"` (the run still makes sense) or `"error"` (the run would be wrong - it is refused). `is_error(w)`
tests the level; errors are listed first. The engine raises `RouteError` (a `ValueError`) for route errors, so
headless runs (`factsimod-run`) refuse them too.

| Name | Purpose |
|---|---|
| `validate_layout(sc)` | Machines / walls / IN / OUT off the floor, overlapping machines, a machine's front (access side) blocked, IN / OUT inside a wall, WIP areas off the floor / overlapping / feeding nothing, duplicate or blocked conveyors. Also includes `validate_routes`, `validate_bom` and `validate_transport`. |
| `validate_routes(sc, ps)` | **Errors** when a wall / machine cuts off a route the run needs: a station with no reachable next machine (or OUT), no worker of the needed skill able to walk to a used machine, a mover pool that cannot get to its pile, a WIP area cut off from its machine, no assembly machine reached by every component. Grouped by the wall that closes the way (`blockers`). **Warning** for a machine no part can reach (it stays idle) - only when there are no errors. |
| `validate_bom(sc)` | Component never supplied, unbalanced supply (one part piles up), WIP area smaller than one kit. |
| `validate_transport(sc)` / `transport_legs(sc)` | Rules that match no leg, OPERATOR at the source, unused mover pools, batch larger than the destination's room, vehicles that cannot stack serving stacked areas. Legs include full bins and supply deliveries. |
| `validate_generators`, `validate_calendars` | Generator settings on a normal machine, parallel jobs on a generator, output places on a wall or off the floor, a campaign without changeover time, belts / arrivals sent to a generator; calendars nobody uses, breaks never inside a shift, no working time. |
| `validate_amounts`, `validate_supplies` | **Error**: a rate machine's product lacks the amount; a depot off the floor / cut off, its vehicles shut out. Warnings: split / scrap without amounts, supply use counted on a missing amount. |
| `supply_rate(sc, product)` | Expected parts per hour from arrivals, or from its own assembly. |

### 16.5 `factsimod.engine.eventlog` – the engine → UI contract

| Name | Purpose |
|---|---|
| `Event(t, entity, etype, event, loc, x0, y0, x1, y1, dur, attrs)` | One log row. |
| `EventType` | Allowed events: `arrive, queue, start, finish, down, up, move, exit, blocked, area_in, area_out, kit_in, consume, pile_in, pickup, drop, away, state, ready, lane_open, lane_close, starved, changeover, task_wait, no_driver, drive, off, on, scrap`. Meanings are in [event_log_spec.md](event_log_spec.md). |
| `EventLog.log(**kw)` | Append an event. |
| `EventLog.to_frame()` | pandas DataFrame sorted by time. |

### 16.6 `factsimod.engine.core` – the simulation

| Name | Purpose |
|---|---|
| `simulate(sc, seed, progress=None)` | **Entry point.** Builds a `Model`, runs it to the horizon, returns `SimResult(log, scenario, horizon)`. `progress(fraction)` is called ~50 times; raising `Cancelled` in it stops the run (chunked running gives the identical event log). |
| `Model(sc, seed)` | Holds the SimPy environment, random generator, path service, machines, workers, WIP areas, belts and kits. |
| `Model.run(progress)` | Starts sources, assemblers and breakdown processes, then runs (in chunks when `progress` is given). |
| `Cancelled` | Exception a progress callback raises to cancel a run (the UI's *Cancel*). |
| `MachineRes` | Machine as a SimPy `PriorityResource` plus an optional finite input buffer. `load`, `full`. |
| `AreaRes` | WIP area as a slot-counting resource plus its free slot positions. `full`. |
| `Ticket` | Reservations a part holds for its next station: buffer slot, area slot, kit-lane slot. |
| `Kit` | Assembly point for one product at one machine. Has one waiting lane per component and the methods `ready()`, `fill()`, `lane_full()` and `poke()`. |
| `Worker` | One worker with a position. Workers are kept in one `FilterStore` per skill. |
| **Processes** | |
| `source(arr)` | Creates parts with the inter-arrival distribution (event `arrive`). |
| `fresh_part(pid, prod, here)` | Reserves the first station, then runs `part`. |
| `part(pid, prod, here, k, frm, nxt)` | Runs routing steps `k…`: travel, park, queue, worker, process, blocking reservation of the next step, then the sink (`exit`) or delivery to a kit. |
| `assembler(kit)` | Waits until a kit is complete, takes it and starts `assemble`. |
| `assemble(kit, taken)` | Consumes the components (`consume`), creates `output_qty` new parts (`arrive` at the machine), processes them and sends them on. |
| `breakdowns(mr)` | Fail after MTBF, wait for the current job, repair for MTTR (`down` / `up`). |
| `puller(mr, area)` | Ruled WIP area: hands the machine the next ready part by the pick rule (`ready`, `starved`, lane events). |
| `generator(mr)`, `generated(...)` | fill parts on output places by the campaign (`Plan`, `OutRes`), changeovers; a full part waits for pick-up. |
| `shifts(kind, obj, off)` | takes a worker / vehicle / machine `off` after its task at each break / shift end and back `on`. |
| `_assign()`, `_trip(...)` | task queue: free vehicle + free driver take the highest-priority task (oldest / nearest). |
| `_use_supply(m, pids)`, `_order(st)`, `deliver(st)` | take a job's consumables (wait if short), reorder, carry a delivery from the depot. |
| `_scrap(...)`, `_setup_scrap(...)`, `_to_bin(m, lost)`, `binned(...)` | Take the scrap share off a part's amounts, fill the machine's bin, send full bins on. |
| `_op_time(m, prod, pids)`, `_split(P, kit)` | minutes for a job (rate machines: amount ÷ rate); shares of a split by amount. |
| `_managed_leg(...)` | Puts the part on the pile (`pile_in`) and waits until it is delivered. |
| `_dispatch(pile, n)`, `_pile_timer(...)` | Releases a batch when full or after `max_wait`. |
| `_carry(pile, items)` | Picks a mover, reserves the next stations and splits trips so batches never deadlock. |
| `_trip(...)` | One trip: operator (machine `away`) / handler / forklift walks empty, loads, carries, unloads (`pickup`, `drop`). |
| `_pick_mover`, `_peek`, `_rule`, `_target_type`, `_timed_self`, `_log_ride`, `_go` | Transport helpers. |
| **Helpers** | |
| `_choose(mtype, here, frm)` | Picks a machine of a type (rules in §15); unreachable machines last. |
| `_choose_kit(parent, comp, here, frm)` | Picks the assembly machine whose kit is closest to complete (reachable first). |
| `_reaches(here, frm, mid)` | Can a part get to machine `mid` on foot or by belt? |
| `_reserve(mr)` | Reserves the machine's buffer slot and WIP-area slot (waits while either is full). |
| `_reserve_next(prod, k, here, frm)` | Reservation for step k: a machine, a kit lane, or `None` (sink). |
| `_reserve_blocking(mr, ...)` | Same as above while holding `mr`. Logs `blocked` if it had to wait. |
| `_travel(pid, here, frm, to, dest)` | Walk, or ride a conveyor if one joins the two stations (belt capacity respected). |
| `_move(entity, etype, a, b, speed, path, via)` | Logs a `move` with its polyline and waits for the travel time. |
| `_deliver(...)` | Brings a component to its kit lane (`kit_in`). |
| `_call_worker(op, dest)` | Takes a worker with the required skill whose home is in the machine's floor region and walks them there. |
| `_proc_time(mr, prod)` | Processing time plus setup time if the product changed. |
| `_free_slot(...)` | Releases a WIP-area slot (`area_out`). |
| `_new_pid()` | Next part id `P1, P2, …`. |

### 16.7 `factsimod.analytics.kpi` – results

| Name | Purpose |
|---|---|
| `kpis(res)` | Builds the KPI dict from the event log (Appendix A). Only the window from warm-up to horizon counts. |
| `replicate(sc, reps, progress=None, first=None)` | Runs `reps` seeds and returns `{kpi: (mean, 95 % CI half-width)}` for throughput, throughput/h, cycle time, WIP at end, average WIP and transport minutes. `first` = KPIs of the base-seed run when already computed. |
| `summarize_runs(rows)` | Mean and CI half-width of the scalar KPIs of several runs (used by the UI after its background runs). |
| `waiting_times(res)` | Queue wait (start − queue) per part and machine visit. |
| `_transport(sc, df, parts, W, H)` | Transport time per leg, wait for batch / mover, mover loaded / empty / idle. |
| `_assembly(sc, parts, W)` | Per assembled product: kits, parts made, and per component the parts used, average kit wait and how often it was the limiting component. |
| `_area_places`, `_area_rules` | WIP area pallet-place use and dwell / pick-rule KPIs. |
| `_generators`, `_tasks`, `_people`, `_breaks`, `_add_availability` | generator KPIs; task waits and people; break windows and availability. |
| `_cost`, `_abc` | cost totals; activity based cost per part, product and order (§6.16). |
| `_amounts`, `_bins`, `_supplies` | Amounts, scrap, balance and bins; supplies. |
| `_walk`, `_time_avg`, `_time_at_least` | Time-weighted averages, maxima and shares of step functions. |
| `_t95(df)` | Student-t 95 % factor. |

### 16.7b `factsimod.analytics.sweep` – experiments

| Name | Purpose |
|---|---|
| `run_sweep(sc, spec, reps=None, jobs=None, progress=None)` | Runs the grid (`combinations`) × replications in parallel processes; returns decision rows, per-run rows, the KPI means table and the best row. |
| `apply(sc, params)` / `set_path(dump, path, value)` | A scenario copy with grid values set (dotted path, `*`, ids, count 0 = remove a pool). |
| `flatten(kpis)` | Nested KPI dict → `{"a.b.c": number}`. |
| `check(means, criteria)` | Per criterion (passed, worst matched value). |
| `write_outputs(out, spec, folder, csv)`, `chart(out)` | `sweep.xlsx`, `sweep_chart.html`, `decision.csv`. |
| `main()` | The `factsimod-sweep` command. |

### 16.8 `factsimod.ui.replay` – event log → animation data

| Name | Purpose |
|---|---|
| `Replay(res)` | Builds everything the viewer needs once, so scrubbing in time is instant. |
| `Track.pos(t)` | Interpolated position of a part or worker (one segment per path leg). `None` before arrival and after exit/consume. |
| `position(entity, t)` | Shortcut to the track. |
| `heading(entity, t)` / `Track.heading(t)` | Direction of travel of the last leg (forklifts and people face where they go). |
| `machine_state(mid, t)` | `down` > `off` (calendar) > `away` > `changeover` > `blocked` > `busy` > `idle`. |
| `off_reason(entity, t)`, `idle_reason(mid, t)` | `break` / `shift` while off; `not_ready` (min dwell) or `supply` while waiting. |
| `ready_count(aid, t)`, `output_count(mid, t)`, `gen_product(mid, t)`, `amounts(t, "out" / "scrap")` | Ready parts in an area, pallets on a generator's output, the product it fills, running amount totals. |
| `queue_len(mid, t)` | Parts waiting at a machine (including its kit lanes). |
| `wip(t)`, `in_process(t)` | Parts in the system, parts being processed. |
| `wip_breakdown(t)` | Total / processing / queued / moving-or-blocked. |
| `area_count(aid, t)` | Parts parked in a WIP area. |
| `to_move(t)` | Parts on transfer piles. `role` = mover type per entity. Operators are only visible while away. |
| `kit_status(t)`, `kit_machines` | Parts waiting per (assembly machine, component). |
| `_steps`, `_path_segs`, `_merge`, `_inside`, `_at` | Step functions, path splitting, interval helpers. |

### 16.9 `factsimod.ui.scene_view` – 3D / 2.5D drawing (three.js through `ui.scene`)

Object names tell the app what was clicked or dragged: `floor`, `m:<machine>`, `a:<area>`, `o:<wall index>`,
`c:<conveyor>`, `src:<arrival index>` (IN), `sink` (OUT), `wh:<worker pool>` / `mh:<mover pool>` (home spots),
`p:<part>`. Everything draggable is a group standing on the floor (`z = 0`). A small JavaScript hook slides
the dragged object along the view direction onto the floor, so it stays under the cursor in the 2.5D view.

| Name | Purpose |
|---|---|
| `SceneView(sc, on_drag_end, on_click)` | Owns the scene; it fills its container and resizes with the window. Click events: `click`, `dblclick` and `fsmctx` (right click without drag). |
| `build()`, `redraw()` | Creates the scene and draws floor, walls, areas, belts, IN / OUT, home spots and machines. |
| `_draw_floor` | Concrete slab with border, 1 m minor and 5 m major grid (one zig-zag polyline each), outline, metre rulers, floor size. |
| `_create_machine` | Machine group (rotated with the machine): plinth, body in the type colour, lighter top cover, door, control panel with screen, yellow / black safety stripe on the access side, stack light (green / amber / red), state ring, queue tower, label. |
| `_draw_area`, `_draw_conveyor`, `_draw_obstacle`, `_draw_docks`, `_home` | WIP area with floor tape and slot marks; belt on legs with rails and chevrons; wall with cap and kick plate; IN / OUT dock pads with arrows; home spots. |
| `place_machine`, `add_machine`, `remove_machine` | Update one machine (position + rotation) without a full redraw. |
| `select(items)` | Amber wire boxes around the selection (a conveyor is traced along its path). |
| `overlay_marker`, `overlay_rect`, `overlay_path`, `clear_overlay` | Tool previews: first corner, measured path with its label, belt being drawn. |
| `set_view("2.5D" / "Top")`, `fit()`, `follow(x, y)` | Camera presets, zoom to the floor, centre on a point. |
| `render(replay, t)` | Per frame: stack lights and state rings (only on change), queue towers, area fill bars, people (body, head, hard hat) and forklifts (body, counterweight, guard, mast, forks, wheels) turned to their heading, parts piled at a spot or riding on the forks / in front of a handler. Returns queue lengths. |
| `clear_dynamic()` | Removes parts and people before a new run. |
| `shade(color, f)`, `STATE_COLOR`, `LIGHTS`, `LIGHT_OF`, `PILE`, … | Colour helper, palette, pile offsets. |

### 16.10 `factsimod.ui` application modules (`FactsimodApp`)

`FactsimodApp` is one class assembled from mixins, one module per part of the screen:

| Module | Main members |
|---|---|
| `app.py` | `build` (header, responsive layout: view + play bar left, collapsible side panel right), `build_side` (tabs), `exp` (expansions that remember open / closed), `dirty` (edit hook), `housekeeping` (0.3 s: commits the undo step after a pause, runs the model check, updates progress), `undo` / `redo` / `restore` / `set_scenario`, `apply(change, *refresh, redraw)` (applies a change, rolls back and explains when the scenario becomes invalid), `select` / `obj_of` / `sel_viz` (selection as `(kind, key)` references), `on_key`, `escape`, `main()` |
| `filemenu.py` | `build_file_menu`, `new_file`, `open_dialog`, `open_path`, `open_scenario`, `save`, `save_as_dialog`, `confirm_discard`, `on_upload` (Excel / JSON → new unsaved file), `export`, `download_template`, `show_format_guide`, `download_results`, `show_help` |
| `tools.py` | `build_toolbar`, `set_tool`, `on_scene_click`, `on_drag_end` (moves the whole selection; a click without movement is ignored), `rect_click`, `belt_click`, `measure_click`, `open_ctx` (context menu), `copy_sel` / `paste` / `duplicate_sel` / `delete_selected`, `rotate_selected`, `nudge`, `align`, `distribute`, `issue_menu` / `goto_issue` |
| `tab_layout.py` | `layout_tab`, `props_panel` (machine / area / wall / conveyor / IN / OUT / multi-selection editors; `_generator_props`, `_scrap_props`, `_area_props`), `machine_list`, `obstacle_list`, `dock_list`, `add_machine`, `add_obstacle`, `rename_dialog` |
| `tab_process.py` | `process_tab`, `product_list` (routing editor + flow line, amounts, scrap %, exit), `bom_list`, `type_list`, `arrival_list`, `worker_list`, `calendar_list`, `calendar_select`, `add_product`, `add_assembly`, `add_purchased`, `add_type`, `add_arrival`, `add_worker`, `add_calendar` |
| `tab_logistics.py` | `logistics_tab`, `area_list`, `add_area`, `add_area_for`, `conveyor_list`, `add_conveyor`, `transport_list`, `add_mover`, `delete_mover`, `add_rule`, `supply_list`, `add_supply` |
| `tab_run.py` | `run_tab`, `issue_list`, `run_sim` (async: `run.io_bound` per run, progress, `Cancelled`), `cancel_simulation`, `show_results`, `pin_baseline`, `clear_baseline` |
| `playback.py` | `build_transport` (play bar, chips, legend), `shift_bands` (break / off-shift bands under the slider), `toggle_play`, `seek`, `on_scrub`, `tick` (50 ms), `render`, `on_follow` |
| `history.py` | `History(state)`: `commit`, `undo`, `redo`, `can_undo`, `can_redo` on whole-scenario JSON snapshots (max 100). |
| `files.py` | `clean_name`, `safe_stem`, `resolve` (only `.json` files inside the scenario folder), `list_scenarios` (hidden autosave copies left out), `autosave_path`, `free_name`, `blank_scenario`, `serial_line` / `assembly_line` / `transport_line` and `TEMPLATES` (*File ▸ New*). |
| `tables.py` | `tables_dialog`: processing times (product × machine), machines and arrival streams as filterable AG Grid tables; paste a block from Excel; every edit goes through `apply`. |

### 16.11 `factsimod.ui.charts`, `factsimod.ui.panels`, `factsimod.cli`

| Name | Purpose |
|---|---|
| `charts.utilisation_fig(k)` | Stacked busy / blocked / down bar per machine. |
| `charts.wait_fig(k)` | Mean queue wait per machine. |
| `charts.gantt_fig(replay)` | Machine timeline (busy / blocked / down intervals). |
| `charts.wip_fig(replay, k)` | WIP over time: in system, in process, per area. |
| `panels.num(label, obj, attr, changed)` | Number field bound to an object attribute. |
| `panels.dist_editor(label, dist, changed)` | Distribution kind + only the parameters that kind needs. |
| `panels.swatch(color)`, `panels.color_button(color, on_pick)` | Colour square; round button with a colour picker. |
| `scenario.edit` | `rename_machine / _type / _product / _mover / _skill` (update every reference), `delete_product`, `next_id`, `free_id`, `type_usage`, `flow`. |
| `cli.main()` | `factsimod-run` headless runner (§9.2). |
| `analytics.sweep.main()` | `factsimod-sweep` parameter sweep (§9.4, §16.7b). |

---

## 17. Tests (`tests/`, 207 tests)

| File | Covers |
|---|---|
| `test_schema.py` | Scenario loading, bad references, save/load |
| `test_layout.py` | Grid, distances, reachability |
| `test_engine_features.py` | Triangular distribution, breakdowns, queue lengths, replications, finite buffers / blocking |
| `test_benchmarks.py` | M/M/1 against queueing theory (accuracy check) |
| `test_replay.py` | Replay tracks |
| `test_wip_conveyor.py` | WIP areas, conveyors, obstacle-free paths, WIP KPIs |
| `test_excel.py` | Export / import round trips, template, error messages |
| `test_transport.py` | No rule = unchanged, batches, max wait, operator away, forklift capacity and measured time, mover shares, handler utilisation, no deadlock, rule specificity, validation, Excel |
| `test_assembly.py` | 6 → 1, different parts and lines, purchased parts, splits, multi-level, kit buffer, no deadlock, parallel assembly machines, BOM validation, Excel BOM |
| `test_routes.py` | A wall across the floor stops the run (error points at the wall), a wall with a gap is walked around and nothing passes through a wall, a walled-off parallel machine stays idle, workers / movers shut in by walls, regions and blockers |
| `test_editor.py` | Rotation (footprint, access side, blocking, simulation), warnings with references, undo history, safe file names, blank scenario, renames / deletes keep references, identical log with progress + cancel, replications with a reused first run |
| `test_pallet_places.py`, `test_dwell_pick.py` | pallet places, levels, lanes, aisles; min dwell, pick rules, lane keys |
| `test_generator.py` | generators: output places, blocking, campaigns, changeovers, KPIs, Excel |
| `test_vehicles.py` | drivers, pallet trucks, priorities, first free, nearest dispatch, orthogonal paths |
| `test_calendars.py` | shifts, breaks, stagger, availability KPIs, Excel |
| `test_amounts.py` | rate times, scrap share, split by amount, amount balance, Excel |
| `test_scrap_bins.py` | scrap bins, setup scrap, bin processing, exit at a collection area, mass balance |
| `test_supplies.py` | deliveries, reorder point, stock-outs, drivers, generators, Excel |
| `test_sweep.py` | grid paths, pool removal, criteria, best combination, outputs, CLI |
| `test_rework_orders_cost.py` | rework, orders, interrupting failures, maintenance, cost, OEE, bottleneck |
| `test_abc.py` | ABC unit cost, reconciliation, setup, rework, waiting beside, trips, assembly, orders |
| `test_usability.py` | plain-word value errors, run-setting checks, capacity pre-check, duplicate product, distribution texts and units, Excel import with all problems, templates, autosave files |

---

## 18. Extending the program

1. **New scenario field:** add it to `models.py` **with a default**, then to `FORMAT` / `_frames` / `import_excel` in `excel_io.py` and to `scenario_schema.md`.
2. **New behaviour in the simulation:** change `core.py`. If the viewer or the KPIs need to see it, add a new event type in `eventlog.py` and update `event_log_spec.md`, `Replay`, `kpi.py` and the tests together.
3. **New KPI:** compute it in `kpi.py` from the event log only, then show it in `FactsimodApp.show_results` and add it to `download_results`.
4. **New editor:** add a `@ui.refreshable_method` to the tab module it belongs to (`tab_*.py`). Change the scenario through `self.apply(change, <panels to refresh>, redraw=...)` for structural changes (it validates and rolls back) or call `self.dirty()` after a plain value edit; undo, the unsaved mark and the model check follow automatically. Never refresh the panel that holds the input being typed in.
5. Finish every change with `pytest -q` passing. The M/M/1 benchmark must stay within tolerance.

Known gaps: kits are not matched to orders (any parts of the right type form a kit), breaks that interrupt a running task, optimisation hooks (the sweep evaluates a grid; it does not search), free (non-90°)
rotation in the editor, a sweep viewer in the app (read `sweep.xlsx` / `sweep_chart.html`), supply depots are
moved by their x / y fields (not dragged). The 3D view needs a WebGL-capable browser.

---

## Appendix A – Result keys (KPIs)

These are the keys of the dict `kpis()` returns. They are the names used in the result workbook and in sweep
criteria (§9.4): nested keys are joined with dots, e.g. `transport.legs.*.wait_mover_p95`.

| Key | Meaning |
|---|---|
| `throughput`, `throughput_per_hour`, `throughput_by_product` | Parts that exited after warm-up (finished products only; consumed components do not count). |
| `cycle_time_mean` | Average exit − arrival. For assembled parts it starts at the earliest component arrival (lead time). |
| `wip_mean`, `wip_max`, `wip_end` | Time-weighted average, peak and final number of physical pieces in the system. |
| `machine_utilisation`, `machine_blocked`, `machine_downtime` | Share of time per machine (divided by capacity for utilisation). |
| `machine_not_ready` | Share of time a machine waited while its area held parts that were not ready yet (min dwell). |
| `machine_available`, `machine_utilisation_available` | Share of time not off (calendar), and utilisation of that available time. |
| `wait_mean_by_machine` | Average queue wait per machine. |
| `worker_walk_m`, `part_travel_m_total` | Walking and handling distances. |
| `wip_areas` | Per area: mean, max, p95, capacity, share of time full, visits; pallet places: m², floor places, levels, m² per pallet, place use mean / max, level use; rules: in rate, stay mean, age at pick mean / max, ready wait mean / max, early picks, mixed lanes, locked share, lane fill. |
| `conveyors` | Per belt: parts carried, average ride time. |
| `machine_away` | Share of time each machine stood still while its operator carried. |
| `transport` | `total_min`, `per_part_mean` and per leg: parts, trips, mean transport time (incl. load/unload), wait for batch, wait for mover (mean, p95, max). Per mover: role, trips, loaded / empty / idle share, loaded / empty metres, `driver_wait_share` (free but no driver), with calendars `available_share`, `busy_of_available`. `tasks` per priority: tasks, wait mean / p95 / max. `people` per worker: busy, operations, driving, walk-to-vehicle shares, trips (+ availability with calendars). |
| `generators`, `generated` | Per generator: made (by product), blocked n / minutes / share, output pick-up wait mean / p95 / max, changeovers n / minutes / share, pallets on its output at the end; `generated` = total made. |
| `breaks` | Per calendar: break windows, mean length, and per queue (parts to move, parts at machines) the mean at break start / end, the max, and the recovery time afterwards. |
| `assembly` | Per assembled product: kits, made, and per component qty, used, `wait_mean`, `limiting`. |
| `amounts` | Products with `attrs`: `output`, `output_per_hour`, `output_by_product`, `scrap`, `scrap_by_machine`, `scrap_by_product`, `scrap_share` per attribute; `balance` per attribute (made, out, scrap, wip, diff ≈ 0); with scrap bins `bins` per machine (full bins, per hour, recycled, in bin at end), `recycled`, `recycle_loss`. |
| `supplies` | per `item@machine`: ordered, deliveries, by_mover, used (per hour), stock_out_min / share / count, lead_mean, stock_end. |
| `oee` | per machine: `availability` = (planned − failures − changeovers) / planned, planned = window − calendar breaks − planned maintenance; `performance` = processing time per slot (setup included) / that run time; `quality` = finished parts not sent back and not lost as scrap (`scrap_rate`); `oee` = A × P × Q. |
| `bottleneck` | active period method: per machine `sole`, `shifting`, `total` share of the window it was the bottleneck, `active` share; `main` = machine with the largest total. Active = processing, repair, changeover. |
| `routing`, `first_pass_yield` | (steps with `goto`): per product rework (sent back), skip (sent ahead), moves `"from>to"`, reworked parts, exits, first-pass yield. |
| `orders`, `orders_done`, `orders_total`, `orders_on_time_share`, `orders_late`, `order_tardiness_mean`, `order_lead_time_mean` | per order: products, qty, released, out, release, due, done, completion, lead_time, lateness (open order: run end − due), on_time. |
| `machine_maintenance` | share of the window each machine was off for planned maintenance. |
| `cost`, `cost_total`, `cost_per_part` | machines, people, vehicles, material, wip_holding, total, per_part and the `by_*` splits. |
| `abc` | (when costed): `products` / `orders` → units, cost, unit_cost, activities / unit_activities (material, process, setup, labour, transport, rework), wait / unit_wait (WIP holding, not in the cost); `finished`, `unfinished`, `support` (scrap bins, deliveries), `unallocated` (window cost that reached no part), `average_per_part`. |
