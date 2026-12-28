"""What the API needs, on top of the Postgres repository.

Postgres is the system of record (scenarios, plans, decisions). Derived objects
that are expensive and immutable per scenario (the operator view, the planner's
network, detections per grace period) are cached in memory. Truth is read only
by `truth()`, which the API uses for /evaluation routes alone.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from dataclasses import asdict, dataclass, replace

from db import CapacityConflict, OutageConflict, Repo, TruckOffRoad
from db.repo import ACCEPT, DISMISS, REVOKE, option_from_json
from detection import Detection, DetectorConfig, OperatorView, detect
from detection.detector import KIND_AT_RISK
from detection.view import scans_by_shipment
from recovery import SOLVERS, Network, OptionsConfig, Plan, RecoveryOption
from recovery.options import MODE_DEDICATED, MODE_LOCAL, MODE_NONE, MODE_PIGGYBACK
from recovery.outage_cost import Stopped, hire, reroute
from recovery.outages import TruckOutage, stopped_legs, stopped_trips, with_outages
from recovery.risk import DelayModel, plan_options
from simulator import generate_scenario
from simulator.models import SCAN_DELIVERED, SCAN_LOADED, TripLeg, TruthRecord
from simulator.trucks import Truck

SCENARIO_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
PLAN_ID = re.compile(r"^p([0-9]{1,6})$")

MAX_COSTS = 256  # answers to "what would this outage cost" kept in memory (each a few hundred bytes)
MAX_WORLDS = 32  # scenarios with trucks off the road kept in memory (each a few MB)

__all__ = ["ScenarioStore", "NotFound", "Conflict", "Invalid", "CapacityConflict", "TruckOffRoad", "SCENARIO_ID"]


class NotFound(KeyError):
    pass


class Conflict(ValueError):
    pass


class Invalid(ValueError):
    pass


def plan_no(plan_id: str) -> int:
    m = PLAN_ID.match(plan_id)
    if not m:
        raise NotFound(plan_id)
    return int(m.group(1))


@dataclass(frozen=True)
class RouteContext:
    """What option rendering needs: legs by id, each shipment's destination, each leg's
    truck capacity (kg, m3) and the capacity still free on it right now."""
    legs: dict
    dest: dict[str, str]
    totals: dict[str, tuple[float, float]]
    free: dict[str, tuple[float, float]]
    stopped: dict[str, str]     # leg_id -> number plate, for legs whose truck is off the road


@dataclass(frozen=True)
class World:
    """A scenario as it stands with some trucks off the road: what the planner may use."""
    outages: tuple[TruckOutage, ...]
    view: OperatorView
    network: Network            # with the transfer buffer
    tight: Network              # without it
    stopped: dict[str, TruckOutage]   # leg_id -> the outage that stops it


@dataclass(frozen=True)
class Fleet:
    trucks: dict[str, Truck]
    truck_of: dict[str, str]          # trip_id -> truck_id
    trips: dict[str, list[list[TripLeg]]]   # truck_id -> its trips' legs, in time order


@dataclass(frozen=True)
class Static:
    """Lookups that never change for a scenario, built once."""
    legs: dict
    dest: dict[str, str]
    ships: dict
    scans: dict
    totals: dict[str, tuple[float, float]]


class ScenarioStore:
    def __init__(self, repo: Repo):
        self.repo = repo
        self._lock = threading.RLock()
        self._views: dict[str, OperatorView] = {}
        self._networks: dict[str, Network] = {}
        self._risk: dict[str, tuple[Network, DelayModel]] = {}
        self._detections: dict[tuple[str, float], list[Detection]] = {}
        self._static: dict[str, Static] = {}
        self._detection_index: dict[tuple[str, float], dict[str, Detection]] = {}
        self._detection_dicts: dict[tuple[str, float], list[dict]] = {}
        self._fleet: dict[str, Fleet] = {}
        self._worlds: OrderedDict[str, World] = OrderedDict()  # scenarios with trucks off the road
        self._costs: OrderedDict[tuple, dict] = OrderedDict()  # outage and everything it depends on -> its cost
        self._base: dict[str, str] = {}  # demo sandbox -> its template (same world, own decisions)

    # ------------------------------------------------------------------ scenarios

    def check(self, sid: str) -> None:
        if not SCENARIO_ID.match(sid) or not self.repo.exists(sid):
            raise NotFound(sid)

    def list(self) -> list[dict]:
        return self.repo.scenarios()

    def summary(self, sid: str) -> dict:
        s = self.repo.scenario(sid) if SCENARIO_ID.match(sid) else None
        if s is None:
            raise NotFound(sid)
        return s

    def create(self, sid: str, seed: int, **knobs) -> dict:
        if self.repo.exists(sid):
            raise Conflict(sid)
        return self.repo.save_scenario(sid, generate_scenario(seed=seed, **knobs))

    # ------------------------------------------------------------------ operator data

    def base(self, sid: str) -> str:
        """Where a scenario's world comes from: itself, or for a demo sandbox, its template.
        A sandbox's world is a copy of the template's, so every cache below is shared and a
        visitor's sandbox costs no extra memory or CPU; only plans and decisions are its own."""
        with self._lock:
            if sid in self._base:
                return self._base[sid]
        b = (self.repo.sandbox_template(sid) if SCENARIO_ID.match(sid) else None) or sid
        with self._lock:
            self._base[sid] = b
        return b

    def view(self, sid: str) -> OperatorView:
        sid = self.base(sid)
        with self._lock:
            if sid not in self._views:
                v = self.repo.view(sid) if SCENARIO_ID.match(sid) else None
                if v is None:
                    raise NotFound(sid)
                self._views[sid] = v
            return self._views[sid]

    def static(self, sid: str) -> Static:
        sid = self.base(sid)
        view = self.view(sid)
        with self._lock:
            if sid not in self._static:
                corridor = {c.corridor_id: c for c in view.corridors}
                trip = {t.trip_id: corridor[t.corridor_id] for t in view.trips}
                self._static[sid] = Static(
                    legs={l.leg_id: l for l in view.legs},
                    dest={s.shipment_id: s.dest_hub for s in view.shipments},
                    ships={s.shipment_id: s for s in view.shipments},
                    scans=scans_by_shipment(view.scans),
                    totals={l.leg_id: (trip[l.trip_id].capacity_kg, trip[l.trip_id].capacity_m3) for l in view.legs})
            return self._static[sid]

    def free_capacity(self, sid: str, free_for: str | None = None) -> dict[str, tuple[float, float]]:
        """Spare capacity left after accepted recoveries. `free_for`: count that
        shipment's own accepted hold as free (its options are priced as if it gave its
        space back). Always read fresh: other operators' decisions change it."""
        free = self.repo.residual_capacity(sid, self.view(sid))
        mine = self.repo.decision(sid, free_for) if free_for else None
        if mine and mine["action"] == ACCEPT:
            _give_back(free, mine["option"])
        return free

    def route_context(self, sid: str, free_for: str | None = None,
                      free: dict[str, tuple[float, float]] | None = None) -> RouteContext:
        st = self.static(sid)
        if free is None:
            free = self.free_capacity(sid, free_for)
        return RouteContext(st.legs, st.dest, st.totals, free, self.stopped_plates(sid))

    def network(self, sid: str) -> Network:
        sid = self.base(sid)
        with self._lock:
            if sid not in self._networks:
                self._networks[sid] = Network(self.view(sid))
            return self._networks[sid]

    def risk_inputs(self, sid: str) -> tuple[Network, DelayModel]:
        """The unbuffered network and the learned delay model, for risk pricing (cached)."""
        sid = self.base(sid)
        with self._lock:
            if sid not in self._risk:
                view = self.view(sid)
                self._risk[sid] = (Network(view, transfer_buffer_h=0.0), DelayModel.from_view(view))
            return self._risk[sid]

    def priced_options(self, sid: str, dets: list[Detection],
                       capacity: dict[str, tuple[float, float]]) -> dict[str, list[RecoveryOption]]:
        """Piggyback's options, priced by expected penalty (recovery/risk.py)."""
        w = self.world(sid)
        return plan_options(w.view, dets, OptionsConfig(), capacity=capacity, tight=w.tight,
                            buffered=w.network, model=self.risk_inputs(sid)[1])

    # ------------------------------------------------------------------ trucks

    def fleet(self, sid: str) -> Fleet:
        """Trucks and the trips each one runs. Part of the timetable, so it never changes."""
        sid = self.base(sid)
        view = self.view(sid)
        with self._lock:
            if sid not in self._fleet:
                truck_of = self.repo.trip_trucks(sid)
                legs: dict[str, list[TripLeg]] = {}
                for l in sorted(view.legs, key=lambda l: (l.trip_id, l.seq)):
                    legs.setdefault(l.trip_id, []).append(l)
                trips: dict[str, list[list[TripLeg]]] = {}
                for t in sorted(view.trips, key=lambda t: (t.departure_h, t.trip_id)):
                    if t.trip_id in truck_of:
                        trips.setdefault(truck_of[t.trip_id], []).append(legs[t.trip_id])
                self._fleet[sid] = Fleet({t.truck_id: t for t in self.repo.trucks(sid)}, truck_of, trips)
            return self._fleet[sid]

    def world(self, sid: str, outages: tuple[TruckOutage, ...] | None = None) -> World:
        """The scenario with its trucks off the road taken out of the timetable. Outages belong
        to the scenario itself, never to a sandbox's template, and are read fresh each time:
        another operator, or another API process, may have just added one."""
        if outages is None:
            outages = self.repo.outages(sid)
        view, net, tight = self.view(sid), self.network(sid), self.risk_inputs(sid)[0]
        if not outages:
            return World((), view, net, tight, {})
        with self._lock:
            w = self._worlds.get(sid)
            if w is None or w.outages != outages:
                trips = stopped_trips(net, self.fleet(sid).truck_of, outages)
                now = with_outages(view, trips)
                w = World(outages, now, Network(now), Network(now, transfer_buffer_h=0.0),
                          {leg: trips[e.trip_id] for leg, e in stopped_legs(net, trips).items()})
                self._worlds[sid] = w
                while len(self._worlds) > MAX_WORLDS:
                    self._worlds.popitem(last=False)
            self._worlds.move_to_end(sid)
            return w

    def stopped_plates(self, sid: str, outages: tuple[TruckOutage, ...] | None = None) -> dict[str, str]:
        """leg_id -> number plate, for every leg whose truck is off the road."""
        stopped = self.world(sid, outages).stopped
        if not stopped:
            return {}
        trucks = self.fleet(sid).trucks
        return {leg: trucks[o.truck_id].plate for leg, o in stopped.items()}

    def truck(self, sid: str, truck_id: str) -> Truck:
        self.check(sid)
        t = self.fleet(sid).trucks.get(truck_id)
        if t is None:
            raise NotFound(truck_id)
        return t

    def affected(self, sid: str, grace_h: float) -> dict[int, list[dict]]:
        """Parcels each outage leaves without a ride, by outage_id: those booked on a leg that
        won't run, and those an accepted recovery put on one. A parcel counts once, at the first
        leg it loses. An accepted recovery replaces the original booking."""
        w = self.world(sid)
        if not w.stopped:
            return {}
        st = self.static(sid)
        decided = self.decisions(sid)
        flagged = {d.shipment_id: d.kind for d in self.detections(sid, grace_h)}
        out: dict[int, list[dict]] = {}
        for s in st.ships.values():
            scans = st.scans.get(s.shipment_id)
            last = scans[-1] if scans else None
            if last and last.event_type == SCAN_DELIVERED:
                continue
            d = decided.get(s.shipment_id)
            recovery = d is not None and d["action"] == ACCEPT
            legs = d["option"]["legs"] if recovery else s.planned_legs.split(";")
            lost = next((l for l in legs if l in w.stopped), None)
            if lost is None:
                continue
            leg = st.legs[lost]
            on_board = not recovery and last is not None and last.event_type == SCAN_LOADED \
                and st.legs[last.leg_id].trip_id == leg.trip_id
            out.setdefault(w.stopped[lost].outage_id, []).append({
                "shipment_id": s.shipment_id, "priority": s.priority, "deadline_h": s.deadline_h,
                "dest_hub": s.dest_hub, "booked_by": "RECOVERY" if recovery else "BOOKING",
                "leg_id": lost, "trip_id": leg.trip_id, "from_hub": leg.from_hub, "to_hub": leg.to_hub,
                "departure_h": leg.departure_h, "on_board": on_board,
                "flagged": flagged.get(s.shipment_id) if d is None else None})
        for rows in out.values():
            rows.sort(key=lambda r: (r["deadline_h"], r["shipment_id"]))
        return out

    def outage_cost(self, sid: str, truck_id: str, outage_id: int, grace_h: float) -> dict:
        """What it would cost to move the parcels an outage leaves without a ride, and what hiring
        a truck instead would. An answer, not an action: nothing is booked. Parcels already in the
        queue are left out, because this outage isn't what stranded them."""
        truck, w = self.truck(sid, truck_id), self.world(sid)
        if not any(o.outage_id == outage_id and o.truck_id == truck_id for o in w.outages):
            raise NotFound(f"no outage {outage_id} in force for {truck_id}")
        st, before = self.static(sid), self.risk_inputs(sid)[0]
        rows = self.affected(sid, grace_h).get(outage_id, [])
        decided = self.decisions(sid)
        free, stopped = self.free_capacity(sid), []
        for r in rows:
            if r["flagged"]:
                continue
            ship, lost = st.ships[r["shipment_id"]], before.by_id[r["leg_id"]]
            start, legs = max(w.view.now, ship.created_h), ship.planned_legs.split(";")
            if r["booked_by"] == "RECOVERY":
                option = decided[r["shipment_id"]]["option"]
                start, legs = option["ready_h"], option["legs"]
                _give_back(free, option)
            i = legs.index(r["leg_id"])
            if r["on_board"] and lost.dep <= w.view.now:  # it stops on the road
                off = w.stopped[r["leg_id"]].from_h
                start = off + (off - lost.dep)
            elif i and legs[i - 1] in before.by_id:
                start = before.by_id[legs[i - 1]].arr
            stopped.append(Stopped(r["shipment_id"], r["from_hub"], start, tuple(legs[i:])))

        key = (sid, outage_id, w.outages, tuple(stopped), hash(frozenset(free.items())))
        with self._lock:
            if key in self._costs:
                self._costs.move_to_end(key)
                return self._costs[key]
        moves, proven = reroute(w.view, stopped, free, before, w.tight, w.network, self.risk_inputs(sid)[1])
        km, rate = hire((before.by_id[l] for l, o in w.stopped.items() if o.outage_id == outage_id),
                        (l for p in stopped for l in p.legs), truck.vehicle_type)
        modes = [m.option.mode for m in moves]
        out = {"outage_id": outage_id, "parcels": len(moves), "in_queue": len(rows) - len(moves),
               "money_inr": round(sum(m.option.cost_inr for m in moves)),
               "late_h": round(sum(m.late_h for m in moves), 1),
               "late_value_inr": round(sum(m.late_value_inr for m in moves)),
               "on_other_trucks": modes.count(MODE_PIGGYBACK) + modes.count(MODE_LOCAL),
               "sent_specially": modes.count(MODE_DEDICATED), "waiting": modes.count(MODE_NONE),
               "proven_cheapest": proven,
               "hire": {"km": round(km), "inr_per_km": rate, "money_inr": round(km * rate)}}
        with self._lock:
            self._costs[key] = out
            while len(self._costs) > MAX_COSTS:
                self._costs.popitem(last=False)
        return out

    def take_off_road(self, sid: str, truck_id: str, from_h: float, until_h: float, reason: str,
                      reported_by: str) -> TruckOutage:
        self.truck(sid, truck_id)
        now = self.view(sid).now
        if from_h < now:
            raise Invalid("an outage can't start in the past; use the time now")
        if until_h <= from_h:
            raise Invalid("the truck must come back after it goes off the road")
        try:
            return self.repo.add_outage(sid, truck_id, from_h, until_h, reason, reported_by)
        except OutageConflict as e:
            raise Conflict(str(e)) from None

    def back_on_road(self, sid: str, truck_id: str, outage_id: int, ended_by: str) -> None:
        self.truck(sid, truck_id)
        if not self.repo.end_outage(sid, truck_id, outage_id, ended_by):
            raise NotFound(f"no outage {outage_id} in force for {truck_id}")

    def detections(self, sid: str, grace_h: float) -> list[Detection]:
        sid = self.base(sid)
        key = (sid, round(grace_h, 2))
        with self._lock:
            if key not in self._detections:
                self._detections[key] = detect(self.view(sid), replace(DetectorConfig(), grace_h=grace_h))
            return self._detections[key]

    def detection_dicts(self, sid: str, grace_h: float) -> list[dict]:
        """Detections as JSON-ready dicts, cached (they never change for a grace period)."""
        sid = self.base(sid)
        key = (sid, round(grace_h, 2))
        dets = self.detections(sid, grace_h)
        with self._lock:
            if key not in self._detection_dicts:
                self._detection_dicts[key] = [asdict(d) for d in dets]
            return self._detection_dicts[key]

    def detection(self, sid: str, grace_h: float, shipment_id: str) -> Detection | None:
        sid = self.base(sid)
        key = (sid, round(grace_h, 2))
        dets = self.detections(sid, grace_h)
        with self._lock:
            if key not in self._detection_index:
                self._detection_index[key] = {d.shipment_id: d for d in dets}
            return self._detection_index[key].get(shipment_id)

    def decisions(self, sid: str) -> dict[str, dict]:
        """Decisions in force, by shipment."""
        return {d["shipment_id"]: d for d in self.repo.decisions(sid)}

    def open_detections(self, sid: str, grace_h: float) -> list[Detection]:
        decided = self.decisions(sid)
        return [d for d in self.detections(sid, grace_h) if d.shipment_id not in decided]

    def options_for(self, sid: str, shipment_id: str, grace_h: float,
                    cap: dict[str, tuple[float, float]] | None = None) -> list[RecoveryOption]:
        """Live options for one flagged shipment, against what capacity is left. The
        shipment's own accepted hold, if any, counts as free for it. Pass `cap` (from
        `free_capacity(sid, free_for=shipment_id)`) to reuse one capacity read."""
        det = self.detection(sid, grace_h, shipment_id)
        if det is None:
            raise NotFound(f"{shipment_id} is not flagged at grace {grace_h} h")
        if cap is None:
            cap = self.free_capacity(sid, free_for=shipment_id)
        return self.priced_options(sid, [det], cap)[shipment_id]

    # ------------------------------------------------------------------ plans

    def create_plan(self, sid: str, solver: str, grace_h: float, time_limit_s: float,
                    include_at_risk: bool = False) -> dict:
        """Plan every stranded shipment nobody has decided on yet, against the capacity
        accepted recoveries have left. AT_RISK parcels are left to watch unless asked:
        the benchmark found rebooking them early costs more than waiting."""
        view = self.view(sid)
        dets = self.open_detections(sid, grace_h)
        if not include_at_risk:  # watch AT_RISK parcels; plan them once they really strand
            dets = [d for d in dets if d.kind != KIND_AT_RISK]
        cap = self.repo.residual_capacity(sid, view)
        options = self.priced_options(sid, dets, cap)
        solve = SOLVERS[solver]
        plan = solve(options, cap, time_limit_s=time_limit_s) if solver == "cpsat" else solve(options, cap)
        n = self.repo.save_plan(sid, plan, grace_h, sum(map(len, options.values())))
        return self.plan_summary(sid, f"p{n}")

    def plans(self, sid: str) -> list[dict]:
        self.check(sid)
        return [_with_id(p) for p in self.repo.plans(sid)]

    def plan_summary(self, sid: str, plan_id: str) -> dict:
        p = next((p for p in self.plans(sid) if p["plan_id"] == plan_id), None)
        if p is None:
            raise NotFound(plan_id)
        return p

    def plan(self, sid: str, plan_id: str) -> tuple[dict, list[RecoveryOption]]:
        summary = self.plan_summary(sid, plan_id)
        return summary, self.repo.plan_choices(sid, plan_no(plan_id))

    def as_plan(self, summary: dict, choices: list[RecoveryOption]) -> Plan:
        return Plan(summary["solver"], {c.shipment_id: c for c in choices}, summary["objective_inr"],
                    summary["status"], summary["solve_s"])

    # ------------------------------------------------------------------ decisions

    def decide(self, sid: str, shipment_id: str, action: str, plan_id: str | None, option_id: str | None,
               note: str, decided_by: str, grace_h: float) -> dict:
        self.check(sid)
        if shipment_id not in self.static(sid).ships:
            raise NotFound(shipment_id)
        option, n = None, None
        if action == ACCEPT:
            if plan_id is not None:
                n = plan_no(plan_id)
                choice = self.repo.plan_choices(sid, n, shipment_id)
                if not choice:
                    raise NotFound(f"{shipment_id} is not in plan {plan_id}")
                option = choice[0]
                if option_id is not None and option_id != option.option_id:
                    raise Invalid(f"plan {plan_id} chose {option.option_id}, not {option_id}")
            elif option_id is not None:
                option = next((o for o in self.options_for(sid, shipment_id, grace_h)
                               if o.option_id == option_id), None)
                if option is None:
                    raise NotFound(f"option {option_id} (options change as capacity is taken; refetch them)")
            else:
                raise Invalid("ACCEPT needs plan_id or option_id")
            if option.mode == MODE_NONE:
                raise Invalid("accepting 'leave it' is not a recovery; DISMISS the flag instead")
        elif plan_id is not None or option_id is not None:
            raise Invalid(f"{action} takes no plan_id or option_id")

        self.fleet(sid)  # cached before the transaction opens, so it needs no second connection

        def off_road(outages: tuple[TruckOutage, ...]) -> list[str]:
            stopped = self.stopped_plates(sid, outages)
            return sorted({stopped[l] for l in option.legs if l in stopped})

        try:
            return self.repo.decide(sid, shipment_id, action, option, n, note, decided_by, off_road=off_road)
        except LookupError as e:
            raise Conflict(str(e)) from None

    def accepted_plan(self, sid: str) -> Plan:
        """The operator's committed recoveries, as a Plan (for replay)."""
        chosen = {}
        for sid_, d in self.decisions(sid).items():
            if d["action"] == ACCEPT:
                chosen[sid_] = option_from_json(d["option"])
        return Plan("decisions", chosen, round(sum(o.penalty_inr for o in chosen.values()), 2), "COMMITTED", 0.0)

    # ------------------------------------------------------------------ truth (evaluation only)

    def truth(self, sid: str) -> tuple[list[TruthRecord], dict[str, float]]:
        self.check(sid)
        return self.repo.truth(self.base(sid))


def _give_back(free: dict[str, tuple[float, float]], option: dict) -> None:
    """Add an accepted recovery's space back to what is free."""
    for leg in option["capacity_legs"]:
        kg, m3 = free[leg]
        free[leg] = (kg + option["weight_kg"], m3 + option["volume_m3"])


def _with_id(p: dict) -> dict:
    return {"plan_id": f"p{p.pop('plan_no')}", **p}


# Re-exported for the app's exception handlers.
ACTIONS = (ACCEPT, DISMISS, REVOKE)
