"""Which truck runs which trip.

The timetable says when trips run, not which vehicle runs them. This gives every trip a
truck with a number plate, so that one vehicle can be taken off the road and everything it
was due to carry can be found.

The assignment is worked out from the timetable alone: no random numbers, so seeded
scenarios and the benchmark stay byte for byte the same, and a scenario saved before trucks
existed gets the same fleet as a new one. A truck only takes a trip it could really make:

- the trip's corridor uses its vehicle type,
- it has finished its last trip and had `TURNAROUND_H` to unload, refuel and change driver,
- it is already at the first hub, or can drive there empty in time (`MAX_EMPTY_RUN_H` at most).

Number plates are made up. They use district code 00, so they can't be mistaken for a real vehicle's.
"""

from __future__ import annotations

from dataclasses import dataclass

from .hubs import road_hours
from .models import Corridor, Hub, Trip

TURNAROUND_H = 4.0
MAX_EMPTY_RUN_H = 12.0

STATE_CODE = {
    "Andhra Pradesh": "AP", "Assam": "AS", "Bihar": "BR", "Chandigarh": "CH", "Chhattisgarh": "CG",
    "Delhi": "DL", "Gujarat": "GJ", "Jharkhand": "JH", "Karnataka": "KA", "Kerala": "KL",
    "Madhya Pradesh": "MP", "Maharashtra": "MH", "Odisha": "OD", "Rajasthan": "RJ", "Tamil Nadu": "TN",
    "Telangana": "TS", "Uttar Pradesh": "UP", "West Bengal": "WB",
}


@dataclass(frozen=True)
class Truck:
    truck_id: str
    plate: str
    vehicle_type: str
    home_hub: str       # where its first trip starts


def assign_trucks(hubs: list[Hub], corridors: list[Corridor], trips: list[Trip]) -> tuple[list[Truck], dict[str, str]]:
    """The fleet, and trip_id -> truck_id for every trip."""
    hub = {h.hub_id: h for h in hubs}
    corridor = {c.corridor_id: c for c in corridors}
    trucks: list[Truck] = []
    by_trip: dict[str, str] = {}
    parked: dict[str, list[tuple[str, float, str]]] = {}   # vehicle type -> (hub, free from, truck_id)

    for t in sorted(trips, key=lambda t: (t.departure_h, t.trip_id)):
        c = corridor[t.corridor_id]
        stops = c.hub_sequence.split(">")
        pool = parked.setdefault(c.vehicle_type, [])
        # The nearest truck that can be there in time; among equals, the one that has waited longest.
        best = None
        for i, (at, free, truck_id) in enumerate(pool):
            if free > t.departure_h:
                continue
            empty = 0.0 if at == stops[0] else road_hours(hub[at], hub[stops[0]])
            if empty <= MAX_EMPTY_RUN_H and free + empty <= t.departure_h:
                key = (empty, free, truck_id)
                if best is None or key < best[0]:
                    best = (key, i)
        if best is not None:
            truck_id = pool.pop(best[1])[2]
        else:
            n = len(trucks) + 1
            truck_id = f"V{n:04d}"
            state = STATE_CODE[hub[stops[0]].state]
            trucks.append(Truck(truck_id, f"{state} 00 PB {n:04d}", c.vehicle_type, stops[0]))
        by_trip[t.trip_id] = truck_id
        pool.append((stops[-1], t.arrival_h + TURNAROUND_H, truck_id))
    return trucks, by_trip
