"""What it costs to get parcels moving again when their truck is off the road.

`reroute` moves them one by one; `hire` prices the other answer, a truck of the same type to run
the stopped trips. Neither changes a booking.

Each parcel that loses its ride is put through the same options and the same prices as a
stranded parcel (options.py, risk.py), and the optimizer picks the cheapest set that fits on
the trucks still running. Two figures come out, and they are never added together:

- `money_inr`: what would be spent, on hand-offs, extra weight on other trucks, and vehicles sent
  specially. This is on top of the original booking, which is treated as already paid for.
- `late_h` and `late_value_inr`: how much later parcels land than their original booking would
  have, past their deadline, and those hours at `value_of_hour_inr` x priority weight. That is a
  weight for choosing between options, not money anyone pays.

Where each parcel starts from:

- still waiting for the truck: the hub where it would have boarded, once its booking gets it there;
- on the truck when it stops: the hub it last left, after a drive back as long as the drive out.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from detection.detector import KIND_AT_RISK, Detection
from detection.view import OperatorView
from simulator.generator import DELIVERY_H
from simulator.hubs import VEHICLE_TYPES

from .network import EffLeg, Network
from .optimizer import solve_cpsat
from .options import (
    MODE_PIGGYBACK,
    PRIORITY_WEIGHT,
    OptionsConfig,
    RecoveryOption,
    generate_options,
)
from .risk import DelayModel, merge_options, risk_adjust


@dataclass(frozen=True)
class Stopped:
    """One parcel that loses its ride: the hub it restarts from, when it is there, and the legs
    it was going to ride from that hub to its destination."""
    shipment_id: str
    hub: str
    at_hub_h: float
    legs: tuple[str, ...]


@dataclass(frozen=True)
class Reroute:
    shipment_id: str
    priority: str
    option: RecoveryOption
    late_h: float               # expected hours late, over what the original booking expected
    late_value_inr: float


def reroute(view: OperatorView, stopped: list[Stopped], capacity: Mapping[str, tuple[float, float]],
            before: Network, tight: Network, buffered: Network, model: DelayModel,
            cfg: OptionsConfig = OptionsConfig(), time_limit_s: float = 5.0) -> tuple[list[Reroute], bool]:
    """The cheapest way to move every parcel in `stopped`. `before` is the network with the truck
    still running (no transfer buffer); `tight` and `buffered` are without it. Also says whether
    the solver proved it the cheapest, or ran out of time with a good answer."""
    if not stopped:
        return [], True
    ships = {s.shipment_id: s for s in view.shipments}
    # AT_RISK is "will be at this hub at `expected_h`", which is what these parcels are.
    dets = [Detection(s.shipment_id, KIND_AT_RISK, p.hub, s.priority, s.deadline_h, view.now, p.at_hub_h,
                      0.0, 1.0, None, "its truck is off the road")
            for p in stopped for s in [ships[p.shipment_id]]]
    options = risk_adjust(
        merge_options(generate_options(view, dets, cfg, network=tight, capacity=dict(capacity)),
                      generate_options(view, dets, cfg, network=buffered, capacity=dict(capacity))),
        tight, model, ships, cfg=cfg)
    # One worker, so the same question gets the same answer (unless it runs out of time).
    plan = solve_cpsat(options, dict(capacity), time_limit_s=time_limit_s, workers=1)
    booked = risk_adjust({p.shipment_id: [_booking(p, ships[p.shipment_id], before, cfg)] for p in stopped},
                         before, model, ships, cfg=cfg)
    out = []
    for p in stopped:
        s, o = ships[p.shipment_id], plan.chosen[p.shipment_id]
        # A parcel the plan happens to deliver sooner is not a saving the outage gets credit for.
        value = max(0.0, (o.penalty_inr - o.cost_inr) - booked[p.shipment_id][0].penalty_inr)
        out.append(Reroute(p.shipment_id, s.priority, o,
                           value / (cfg.value_of_hour_inr * PRIORITY_WEIGHT[s.priority]), value))
    return out, plan.status == "OPTIMAL"


def hire(lost: Iterable[EffLeg], ridden: Iterable[str], vehicle_type: str) -> tuple[float, float]:
    """(km, rupees per km) for a hired truck of the same type to run the stopped trips. Each trip
    is run from the first stopped leg that carries one of these parcels to the last."""
    ridden = set(ridden)
    trips: dict[str, list[EffLeg]] = {}
    for e in sorted(lost, key=lambda e: e.seq):
        trips.setdefault(e.trip_id, []).append(e)
    km = 0.0
    for legs in trips.values():
        used = [i for i, e in enumerate(legs) if e.leg_id in ridden]
        if used:
            km += sum(e.distance_km for e in legs[used[0]:used[-1] + 1])
    return km, next(v.cost_per_km_inr for v in VEHICLE_TYPES if v.code == vehicle_type)


def _booking(p: Stopped, s, before: Network, cfg: OptionsConfig) -> RecoveryOption:
    """The original booking as an option, so its lateness is judged the same way as the reroute's."""
    last = before.by_id.get(p.legs[-1])
    delivered = last.arr + DELIVERY_H if last else None
    late = max(0.0, delivered - s.deadline_h) if last else cfg.unrecovered_lateness_h
    return RecoveryOption(f"{p.shipment_id}:BOOKED", p.shipment_id, MODE_PIGGYBACK, p.hub, p.at_hub_h, p.legs, (),
                          None, delivered, late, 0.0, 0.0, s.weight_kg, s.volume_m3, "original booking")
