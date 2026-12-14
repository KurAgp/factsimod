"""Event log: the contract between the DES engine and every consumer
(viewer, KPI module, exports, future live-data adapters).

Rules (see docs/event_log_spec.md):
- Append-only, sorted by time.
- Movement events carry both endpoints and a duration, so the viewer can
  interpolate without knowing any simulation logic.
- Never put UI concepts (colours, pixels) in the log.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

import pandas as pd

EntityType = Literal["machine", "worker", "part", "mover", "area"]
EventType = Literal[
    "arrive",  # part created at source
    "queue",  # part waits for machine
    "start",  # processing starts (machine, part)
    "finish",  # processing ends
    "down",  # machine breakdown starts
    "up",  # machine repaired
    "move",  # part or worker travels from (x0,y0) to (x1,y1) over [t, t+dur]
    "exit",  # part leaves the system
    "blocked",  # machine finished but cannot release the part (downstream buffer full); t = block start, dur = length
    "area_in",  # part parks in WIP area `loc` (x0, y0 = slot); attrs.machine = machine it waits for
    "area_out",  # part leaves WIP area `loc` towards its machine
    "kit_in",  # component reaches assembly machine `loc` and waits in its kit lane (attrs.kit = product made)
    "consume",  # component is used up by an assembly at `loc` (attrs.into = new part ids); part disappears
    "pile_in",  # part put on the transfer pile beside station `loc` (attrs.to = next machine type / SINK)
    "pickup",  # part taken from the pile (attrs.mover, role, ready = batch-complete time, leg = "FROM>TO")
    "drop",  # part unloaded at station `loc` by attrs.mover
    "away",  # machine stopped while its operator carries a batch; t = start, dur
    "state",  # generic state change (machine: idle/busy/blocked/down)
    "ready",  # part in a WIP area with min_dwell has aged enough to leave (attrs.age, born_at)
    "lane_open",  # (etype area) a lane of WIP area `loc` takes a key (attrs.lane, key)
    "lane_close",  # (etype area) lane takes no more parts (attrs.why = full / timeout) or is empty again (why = empty)
    "starved",  # machine idle while parts for it stand in its area but none may go; t = start, dur, attrs.reason
    "changeover",  # generator switches product at a campaign change; t = start, dur, attrs.from / to
    "task_wait",  # (etype mover) a trip task got its vehicle (entity) and driver; t = task ready, dur = wait
    "no_driver",  # (etype mover) vehicle stood free while a task waited for it and no driver was free; t, dur
    "drive",  # (etype worker) a driver drove vehicle attrs.mover over [t, t+dur]; x0,y0 got on, x1,y1 got off
    "off",  # worker / mover / machine leaves for a break or the end of its shift (attrs.reason, until, late)
    "on",  # ... and is back
    "scrap",  # (etype machine) material lost at a step: attrs.part, product, op, amounts {attr: amount}
]


@dataclass(slots=True)
class Event:
    t: float
    entity: str
    etype: EntityType
    event: EventType
    loc: str = ""  # station id where it happens
    x0: float | None = None
    y0: float | None = None
    x1: float | None = None
    y1: float | None = None
    dur: float = 0.0
    attrs: dict = field(default_factory=dict)


class EventLog:
    def __init__(self) -> None:
        self.events: list[Event] = []

    def log(self, **kw) -> Event:
        ev = Event(**kw)
        self.events.append(ev)
        return ev

    def to_frame(self) -> pd.DataFrame:
        if not self.events:
            return pd.DataFrame(columns=list(Event.__dataclass_fields__))
        df = pd.DataFrame([asdict(e) for e in self.events])
        return df.sort_values("t", kind="stable").reset_index(drop=True)

    def __len__(self) -> int:
        return len(self.events)
