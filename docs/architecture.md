# Architecture

```
 Excel / JSON ──► Scenario (pydantic) ──► PathService (grid + A*)
                        │                        │
                        ▼                        ▼
                  DES engine (SimPy) ──► Event log (pandas)
                                             │          │
                                             ▼          ▼
                                     Replay tracks   KPIs
                                             │          │
                                             ▼          ▼
                                 NiceGUI canvas + panels (editor)
                                             │
                    user edits ──────────────┘ → Scenario → re-run
```

Principles
1. Simulate first, replay after: the viewer never runs model logic, so it can pause,
   scrub and change speed freely, and can be replaced (PixiJS, three.js, 3D) without
   touching the engine.
2. Layout drives travel: distances always come from the grid, so moving a machine
   changes walking and handling times automatically.
3. One schema: UI, Excel and engine all read and write the same `Scenario`.
4. Extensions plug into the same contracts: optimisation (Pyomo/CP-SAT) writes
   dispatch rules or schedules into the scenario; observed data can set
   scenario parameters (calibration) or be replayed as an event log.
