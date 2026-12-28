"""Trucks off the road: which trips stop, and what the planner may still use.

An outage takes one truck away between two times. A trip that truck was due to run stops
if any part of it falls inside: legs that finish before the outage starts still run, and
the rest of that trip doesn't. (If a truck breaks down halfway, we don't assume it carries
on once it's repaired.) Trips that start after the truck is back run as planned.

To the planner a stopped trip is the same as a known breakdown, so this adds one
TRIP_BREAKDOWN per stopped trip to the operator's view and changes nothing else.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from detection.view import OperatorView
from simulator.models import DISRUPTION_TRIP_BREAKDOWN, Disruption

from .network import EffLeg, Network


@dataclass(frozen=True)
class TruckOutage:
    outage_id: int
    truck_id: str
    from_h: float
    until_h: float
    reason: str
    reported_by: str
    reported_at: str


def stopped_trips(net: Network, truck_of: Mapping[str, str], outages: Iterable[TruckOutage]) -> dict[str, TruckOutage]:
    """trip_id -> the outage that stops it (the earliest, if several do). `net` is the network
    without these outages, so a trip already running late is judged on its real times."""
    by_truck: dict[str, list[TruckOutage]] = {}
    for o in sorted(outages, key=lambda o: (o.from_h, o.outage_id)):
        by_truck.setdefault(o.truck_id, []).append(o)
    if not by_truck:
        return {}
    times: dict[str, tuple[float, float]] = {}
    for e in net.legs:
        a, b = times.get(e.trip_id, (e.dep, e.arr))
        times[e.trip_id] = (min(a, e.dep), max(b, e.arr))
    out = {}
    for trip_id, (dep, arr) in times.items():
        hit = next((o for o in by_truck.get(truck_of.get(trip_id, ""), ()) if dep < o.until_h and arr > o.from_h), None)
        if hit:
            out[trip_id] = hit
    return out


def stopped_legs(net: Network, stopped: Mapping[str, TruckOutage]) -> dict[str, EffLeg]:
    """The legs that won't run, by leg_id."""
    return {e.leg_id: e for e in net.legs if e.trip_id in stopped and e.arr > stopped[e.trip_id].from_h}


def with_outages(view: OperatorView, stopped: Mapping[str, TruckOutage]) -> OperatorView:
    """The operator's view with each stopped trip added as a known breakdown."""
    extra = [Disruption(f"truck-{o.outage_id}-{trip_id}", DISRUPTION_TRIP_BREAKDOWN, o.from_h, o.until_h,
                        trip_id=trip_id)
             for trip_id, o in sorted(stopped.items())]
    # Last, because Network keeps one breakdown per trip; `stopped_trips` only sees legs an
    # earlier known breakdown left running, so the outage is always the earlier of the two.
    return replace(view, disruptions=[*view.disruptions, *extra])
