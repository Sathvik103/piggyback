"""Trucks: who runs which trip, and what happens when one is off the road."""

import threading
from collections import defaultdict

import psycopg
import pytest
from fastapi.testclient import TestClient

from api import create_app
from db import Repo, TruckOffRoad
from detection import OperatorView
from recovery import Network, leg_capacity
from recovery.optimizer import capacity_violations
from recovery.outage_cost import Stopped, hire, reroute
from recovery.outages import TruckOutage, stopped_legs, stopped_trips, with_outages
from recovery.risk import DelayModel
from simulator import generate_scenario
from simulator.hubs import road_hours, road_km
from simulator.models import Corridor, Hub, Lane, Shipment, Trip, TripLeg
from simulator.trucks import MAX_EMPTY_RUN_H, TURNAROUND_H, assign_trucks

# ------------------------------------------------------------------ the fleet


@pytest.mark.parametrize("seed", [42, 7, 1])
def test_every_trip_gets_a_truck_that_could_really_make_it(seed):
    sc = generate_scenario(seed=seed, n_shipments=300)
    trucks, by_trip = assign_trucks(sc.hubs, sc.corridors, sc.trips)
    truck = {t.truck_id: t for t in trucks}
    corridor = {c.corridor_id: c for c in sc.corridors}
    hub = {h.hub_id: h for h in sc.hubs}
    assert set(by_trip) == {t.trip_id for t in sc.trips} and set(by_trip.values()) == set(truck)

    runs = defaultdict(list)
    for t in sorted(sc.trips, key=lambda t: t.departure_h):
        c = corridor[t.corridor_id]
        assert truck[by_trip[t.trip_id]].vehicle_type == c.vehicle_type
        runs[by_trip[t.trip_id]].append((t, c.hub_sequence.split(">")))
    for truck_id, trips in runs.items():
        assert trips[0][1][0] == truck[truck_id].home_hub
        for (a, a_stops), (b, b_stops) in zip(trips, trips[1:], strict=False):
            empty = 0.0 if a_stops[-1] == b_stops[0] else road_hours(hub[a_stops[-1]], hub[b_stops[0]])
            assert empty <= MAX_EMPTY_RUN_H
            assert a.arrival_h + TURNAROUND_H + empty <= b.departure_h + 1e-9


def test_plates_are_unique_and_cannot_be_real():
    sc = generate_scenario(seed=42, n_shipments=300)
    trucks, _ = assign_trucks(sc.hubs, sc.corridors, sc.trips)
    assert len({t.plate for t in trucks}) == len(trucks)
    assert all(t.plate.split()[1] == "00" for t in trucks)  # no district uses code 00
    assert assign_trucks(sc.hubs, sc.corridors, sc.trips)[0] == trucks  # nothing random


# ------------------------------------------------------------------ what an outage stops


@pytest.fixture(scope="module")
def net():
    sc = generate_scenario(seed=42, n_shipments=300)
    view = OperatorView.from_scenario(sc)
    return view, Network(view), assign_trucks(sc.hubs, sc.corridors, sc.trips)[1]


def _outage(truck_id, a, b, n=1):
    return TruckOutage(n, truck_id, a, b, "", "x", "")


def _future_trip(network, min_legs=1):
    legs = defaultdict(list)
    for e in network.legs:
        legs[e.trip_id].append(e)
    return next((t, sorted(ls, key=lambda e: e.seq)) for t, ls in sorted(legs.items())
                if len(ls) >= min_legs and min(e.dep for e in ls) > network.now + 1)


def test_an_outage_stops_only_that_trucks_trips_in_that_time(net):
    view, network, truck_of = net
    trip, legs = _future_trip(network)
    dep, arr = legs[0].dep, legs[-1].arr
    truck = truck_of[trip]

    def stops(a, b):
        return trip in stopped_trips(network, truck_of, [_outage(truck, a, b)])

    assert stops(dep - 1, dep + 1) and stops(dep + 0.1, dep + 0.2) and stops(arr - 0.1, arr + 5)
    assert not stops(dep - 1, dep)        # back just in time to leave
    assert not stops(arr, arr + 5)        # already finished
    others = stopped_trips(network, truck_of, [_outage(truck, dep, arr)])
    assert {truck_of[t] for t in others} == {truck}


def test_a_truck_that_stops_halfway_still_finishes_its_earlier_legs(net):
    view, network, truck_of = net
    trip, legs = _future_trip(network, min_legs=2)
    o = _outage(truck_of[trip], legs[0].arr, legs[0].arr + 1)
    stopped = stopped_trips(network, truck_of, [o])
    assert set(stopped_legs(network, stopped)) == {e.leg_id for e in legs[1:]}


def test_the_planner_loses_exactly_the_stopped_legs(net):
    view, network, truck_of = net
    trip, legs = _future_trip(network, min_legs=2)
    # Two outages on one trip: the earlier one decides, whatever order they were reported in.
    late, early = _outage(truck_of[trip], legs[1].dep, 140, 1), _outage(truck_of[trip], legs[0].dep, legs[0].dep + 1, 2)
    stopped = stopped_trips(network, truck_of, [late, early])
    assert stopped[trip] == early
    for buffer in (None, 0.0):
        before = Network(view, transfer_buffer_h=buffer)
        after = Network(with_outages(view, stopped), transfer_buffer_h=buffer)
        assert set(before.by_id) - set(after.by_id) == set(stopped_legs(network, stopped))
        assert not set(after.by_id) - set(before.by_id)
    assert with_outages(view, {}).disruptions == view.disruptions


# ------------------------------------------------------------------ what an outage costs


def _two_trucks(deadline_h, priority="STANDARD"):
    """100 kg from A to B, booked on the 40:00 truck. The next one leaves at 60:00."""
    hubs = [Hub("A", "A", "Karnataka", 12.97, 77.59, 100), Hub("B", "B", "Karnataka", 13.67, 77.59, 100)]
    runs = [("T1", 40.0), ("T2", 60.0)]
    parcel = Shipment("S1", "A", "B", priority, 100.0, 0.5, 30.0, deadline_h, "T1-1", 45.0)
    return OperatorView(36.0, hubs, [Lane("L", "A", "B", 100.0, 5.0)],
                        [Corridor("C", "A>B", "TATA407_14FT", 24, 40.0, 2500.0, 18.0, 22.0)],
                        [Trip(n, "C", dep, dep + 5) for n, dep in runs],
                        [TripLeg(f"{n}-1", n, 1, "L", "A", "B", dep, dep + 5, 500.0, 5.0) for n, dep in runs],
                        [parcel], [], [])


def _cost(view, stopped, trip_ids):
    before = Network(view, transfer_buffer_h=0.0)
    now = with_outages(view, {t: TruckOutage(1, "V1", view.now, 200.0, "", "", "") for t in trip_ids})
    return reroute(view, stopped, leg_capacity(view), before, Network(now, transfer_buffer_h=0.0), Network(now),
                   DelayModel.from_view(view))


@pytest.mark.parametrize("deadline_h, late_h", [
    (62.0, 3.5),    # booked on time; the next truck delivers at 65.5
    (66.0, 0.0),    # the next truck is still in time
    (44.0, None),   # too late for the next truck to be worth it
])
def test_cost_of_one_parcel_by_hand(deadline_h, late_h):
    view = _two_trucks(deadline_h)
    (move,), proven = _cost(view, [Stopped("S1", "A", 36.0, ("T1-1",))], ["T1"])
    assert proven
    if late_h is None:
        # 21.5 h late on the next truck would weigh Rs 10,750, so a vehicle goes: 36 + 2 h to get it
        # ready + 1.5 h to find one. Only lateness beyond the 1.5 h it was booked to be late counts.
        a, b = view.hubs
        arrives = 39.5 + road_hours(a, b) + 0.5
        assert move.option.mode == "DEDICATED" and move.option.cost_inr == pytest.approx(22 * road_km(a, b), abs=0.01)
        assert move.late_h == pytest.approx(max(0.0, arrives - 45.5), abs=0.01)
    else:
        # One hand-off (Rs 60) and 100 kg x 100 km x Rs 0.004 (Rs 40).
        assert move.option.legs == ("T2-1",) and move.option.cost_inr == 100.0
        assert move.late_h == pytest.approx(late_h)
        assert move.late_value_inr == pytest.approx(250 * 2 * late_h)


def test_nothing_stopped_costs_nothing():
    assert _cost(_two_trucks(62.0), [], ["T1"]) == ([], True)


def test_rerouted_parcels_fit_and_avoid_the_stopped_truck(scenario):
    view = OperatorView.from_scenario(scenario)
    before = Network(view, transfer_buffer_h=0.0)
    booked = defaultdict(list)
    for s in view.shipments:
        legs = s.planned_legs.split(";")
        for i, l in enumerate(legs):
            if l in before.by_id and before.by_id[l].dep > view.now + 6:
                e = before.by_id[l]
                booked[e.trip_id].append(Stopped(s.shipment_id, e.from_hub, view.now, tuple(legs[i:])))
                break
    trip, stopped = max(booked.items(), key=lambda x: (20 < len(x[1]) < 60, len(x[1]), x[0]))
    moves, _ = _cost(view, stopped, [trip])
    assert len(moves) == len(stopped) > 20
    assert not [l for m in moves for l in m.option.legs if before.by_id[l].trip_id == trip]
    chosen = type("P", (), {"chosen": {m.shipment_id: m.option for m in moves}})
    assert capacity_violations(chosen, leg_capacity(view)) == []
    assert all(m.late_h >= 0 and m.option.cost_inr >= 0 for m in moves)


def test_a_hired_truck_runs_only_the_part_that_carries_parcels(net):
    network = net[1]
    trip = next(e.trip_id for e in network.legs if e.seq == 3)
    legs = sorted((e for e in network.legs if e.trip_id == trip), key=lambda e: e.seq)
    km, rate = hire(legs, [legs[1].leg_id], "LCV_20FT")
    assert (km, rate) == (legs[1].distance_km, 32.0)
    assert hire(legs, [legs[0].leg_id, legs[2].leg_id], "MXL_32FT") == (sum(e.distance_km for e in legs[:3]), 48.0)
    assert hire(legs, [], "MXL_32FT")[0] == 0


# ------------------------------------------------------------------ the API (Postgres)

SID = "trk7"


@pytest.fixture(scope="module")
def client(pg_url, make_user):
    r = Repo(pg_url, max_size=1)
    r.delete_scenario(SID)
    r.close()
    password = make_user("truck-op")
    with TestClient(create_app(pg_url)) as c:
        assert c.post("/auth/login", json={"username": "truck-op", "password": password}).status_code == 200
        r = c.post("/scenarios", json={"scenario_id": SID, "seed": 7, "n_shipments": 1500})
        assert r.status_code == 201, r.text
        yield c


def _url(*parts):
    return "/".join([f"/scenarios/{SID}/trucks", *map(str, parts)])


def _off(client, truck_id, a, b, **more):
    return client.post(_url(truck_id, "outages"), json={"from_h": a, "until_h": b, **more})


def _truck_of(client, leg_id):
    trip = leg_id.rsplit("-", 1)[0]
    return client.app.state.store.fleet(SID).truck_of[trip]


def _piggyback_choice(client):
    """A stranded parcel whose plan rides a truck, the plan, and that truck."""
    plan = client.post(f"/scenarios/{SID}/plans", json={"solver": "cpsat"}).json()
    choices = client.get(f"/scenarios/{SID}/plans/{plan['plan_id']}", params={"mode": "PIGGYBACK"}).json()["choices"]
    c = choices[0]
    assert c["off_road"] == []
    return plan["plan_id"], c, _truck_of(client, c["legs"][0])


def test_list_and_detail(client):
    rows = client.get(_url()).json()
    assert rows and all(r["outages"] == [] for r in rows)
    one = client.get(_url(rows[0]["truck_id"])).json()
    assert one["plate"] == rows[0]["plate"] and one["trips"] and one["outages"] == []
    seen = {t["status"] for r in rows[:60] for t in client.get(_url(r["truck_id"])).json()["trips"]}
    assert seen >= {"DONE", "RUNNING", "PLANNED"}
    assert client.get(_url("V9999")).status_code == 404
    assert client.get("/scenarios/nope/trucks").status_code == 404


def test_off_the_road_and_back(client):
    plan_id, choice, truck = _piggyback_choice(client)
    ship = choice["shipment_id"]
    base = f"/scenarios/{SID}"
    before = client.get(f"{base}/shipments/{ship}/options").json()

    r = _off(client, truck, 36, 140, reason="  accident repair ")
    assert r.status_code == 201, r.text
    o = r.json()["outages"][0]
    assert o["reason"] == "accident repair" and o["reported_by"] == "truck-op" and o["trips_stopped"] >= 1
    stopped = {t["trip_id"] for t in r.json()["trips"] if t["status"] in ("STOPPED", "CUT_SHORT")}
    assert choice["legs"][0].rsplit("-", 1)[0] in stopped
    listed = next(t for t in client.get(_url()).json() if t["truck_id"] == truck)
    assert listed["outages"][0]["parcels"] == len(o["parcels"])

    # The saved plan says so, can't be accepted, and new options and plans avoid the truck.
    saved = client.get(f"{base}/plans/{plan_id}").json()["choices"]
    assert next(c for c in saved if c["shipment_id"] == ship)["off_road"] == [r.json()["plate"]]
    no = client.post(f"{base}/decisions", json={"shipment_id": ship, "action": "ACCEPT", "plan_id": plan_id})
    assert no.status_code == 409 and no.json()["off_road"] == [r.json()["plate"]]
    after = client.get(f"{base}/shipments/{ship}/options").json()
    assert not {l.rsplit("-", 1)[0] for x in after for l in x["legs"]} & stopped
    again = client.post(f"{base}/plans", json={"solver": "greedy"}).json()
    legs = {l for c in client.get(f"{base}/plans/{again['plan_id']}").json()["choices"] for l in c["legs"]}
    assert not {l.rsplit("-", 1)[0] for l in legs} & stopped
    hub = client.get(f"{base}/hubs/{choice['from_hub']}", params={"window_h": 100}).json()
    assert not {d["trip_id"] for d in hub["departures"]} & stopped
    # It is this truck's outage, not a disruption the operator can't undo.
    assert not any(d["disruption_id"].startswith("truck-") for d in client.get(f"{base}/disruptions").json())

    # Back early: everything is as it was.
    back = client.post(_url(truck, "outages", o["outage_id"], "end"))
    assert back.status_code == 200 and back.json()["outages"] == []
    assert client.get(f"{base}/shipments/{ship}/options").json() == before
    assert client.post(_url(truck, "outages", o["outage_id"], "end")).status_code == 404


def test_a_trip_already_under_way_is_cut_short(client):
    rows = client.get(_url()).json()
    truck, trip = next((r["truck_id"], t) for r in rows for t in client.get(_url(r["truck_id"])).json()["trips"]
                       if t["status"] == "RUNNING")
    out = _off(client, truck, 36, trip["arrival_h"] + 0.5).json()
    by_id = {t["trip_id"]: t["status"] for t in out["trips"]}
    assert by_id[trip["trip_id"]] == "CUT_SHORT"
    client.post(_url(truck, "outages", out["outages"][0]["outage_id"], "end"))

    later = next(t for r in rows for t in client.get(_url(r["truck_id"])).json()["trips"] if t["status"] == "PLANNED")
    truck = _truck_of(client, later["trip_id"] + "-1")
    out = _off(client, truck, later["departure_h"], later["arrival_h"]).json()
    assert next(t for t in out["trips"] if t["trip_id"] == later["trip_id"])["status"] == "STOPPED"
    client.post(_url(truck, "outages", out["outages"][0]["outage_id"], "end"))


def test_affected_parcels_are_the_ones_booked_on_the_stopped_legs(client):
    s = client.app.state.store
    st = s.static(SID)
    delivered = {i for i, e in st.scans.items() if e[-1].event_type == "DELIVERED"}
    booked = defaultdict(set)
    for ship in st.ships.values():
        if ship.shipment_id not in delivered:
            for l in ship.planned_legs.split(";"):
                booked[l].add(ship.shipment_id)
    # The truck with the most parcels still to carry.
    net = s.network(SID)
    ahead = {l: v for l, v in booked.items() if l in net.by_id and net.by_id[l].arr > 36}
    leg = max(ahead, key=lambda l: (len(ahead[l]), l))
    truck = _truck_of(client, leg)
    r = _off(client, truck, 36, 144).json()
    o = r["outages"][0]
    got = {p["shipment_id"]: p for p in o["parcels"]}
    lost = {l for l, x in s.world(SID).stopped.items() if x.outage_id == o["outage_id"]}
    assert set(got) == set().union(*(booked[l] for l in lost)) and ahead[leg] <= set(got)
    assert all(p["leg_id"] in lost and p["booked_by"] == "BOOKING" for p in got.values())
    for i, p in got.items():
        last = st.scans[i][-1] if i in st.scans else None
        if p["on_board"]:
            assert last.event_type == "LOADED" and st.legs[last.leg_id].trip_id == p["trip_id"]
    client.post(_url(truck, "outages", o["outage_id"], "end"))


def test_an_accepted_recovery_on_a_stopped_truck_is_reported(client):
    plan_id, choice, truck = _piggyback_choice(client)
    ship, base = choice["shipment_id"], f"/scenarios/{SID}"
    r = client.post(f"{base}/decisions", json={"shipment_id": ship, "action": "ACCEPT", "plan_id": plan_id})
    assert r.status_code == 201, r.text
    assert client.get(f"{base}/shipments/{ship}").json()["decision"]["off_road"] == []

    out = _off(client, truck, 36, 140).json()
    hit = next(p for p in out["outages"][0]["parcels"] if p["shipment_id"] == ship)
    assert hit["booked_by"] == "RECOVERY" and hit["leg_id"] in choice["legs"]
    assert client.get(f"{base}/shipments/{ship}").json()["decision"]["off_road"] == [out["plate"]]
    # Replayed against what really happens, that recovery now fails.
    k = client.get(f"{base}/evaluation/decisions", params={"outcomes": True}).json()
    assert k["accepted"] == 1
    assert next(x for x in k["outcomes"] if x["shipment_id"] == ship)["status"] in ("FAILED", "UNNECESSARY")
    # Revoked, it goes back in the queue with options that avoid the truck.
    assert client.post(f"{base}/decisions", json={"shipment_id": ship, "action": "REVOKE"}).status_code == 201
    queue = client.get(f"{base}/detections", params={"status": "open"}).json()["items"]
    assert ship in {d["shipment_id"] for d in queue}
    client.post(_url(truck, "outages", out["outages"][0]["outage_id"], "end"))


def test_outage_cost(client, make_user):
    rows = client.get(_url()).json()
    s, busy = client.app.state.store, None
    for row in rows:
        out = _off(client, row["truck_id"], 36, 108).json()["outages"][0]
        if sum(p["flagged"] is None for p in out["parcels"]) >= 10:
            busy = row["truck_id"]
            break
        client.post(_url(row["truck_id"], "outages", out["outage_id"], "end"))
    url = _url(busy, "outages", out["outage_id"], "cost")
    c = client.get(url).json()
    assert c["parcels"] + c["in_queue"] == len(out["parcels"])
    assert c["in_queue"] == sum(p["flagged"] is not None for p in out["parcels"])
    assert c["on_other_trucks"] + c["sent_specially"] + c["waiting"] == c["parcels"]
    assert c["money_inr"] > 0 and c["late_h"] >= 0
    vehicle = next(r["vehicle_type"] for r in rows if r["truck_id"] == busy)
    assert c["hire"]["inr_per_km"] == {"TATA407_14FT": 22, "LCV_20FT": 32, "MXL_32FT": 48}[vehicle]
    h = c["hire"]  # km is rounded, the money isn't worked out from the rounded figure
    assert h["money_inr"] == pytest.approx(h["km"] * h["inr_per_km"], abs=h["inr_per_km"])
    # Only an answer: nothing is booked, and worked out again from scratch it is the same.
    assert client.get(f"/scenarios/{SID}/decisions").json() == []
    s._costs.clear()
    assert client.get(url).json() == c
    v = TestClient(client.app)
    assert v.get(url).status_code == 401
    v.post("/auth/login", json={"username": "cost-viewer", "password": make_user("cost-viewer", "viewer")})
    assert v.get(url).json() == c
    # Another truck's outage, one that never was, and one that is over.
    other = next(r["truck_id"] for r in rows if r["truck_id"] != busy)
    assert client.get(_url(other, "outages", out["outage_id"], "cost")).status_code == 404
    assert client.get(_url(busy, "outages", 999999, "cost")).status_code == 404
    client.post(_url(busy, "outages", out["outage_id"], "end"))
    assert client.get(url).status_code == 404


def test_outage_cost_starts_each_parcel_where_it_is(client, monkeypatch):
    """On the road when the truck stops: back at the last hub after a drive as long as the drive
    out. Waiting: at the hub when its booking gets it there."""
    import api.store as store
    s, seen = client.app.state.store, {}
    real = store.reroute

    def spy(view, stopped, *args):
        seen.update({p.shipment_id: p for p in stopped})
        return real(view, stopped, *args)

    monkeypatch.setattr(store, "reroute", spy)
    net, st = s.risk_inputs(SID)[0], s.static(SID)
    on_road = waiting = 0
    for row in client.get(_url()).json():
        if on_road and waiting:
            break
        o = _off(client, row["truck_id"], 37, 109).json()["outages"][0]
        if any(p["on_board"] or p["leg_id"][-1] != "1" for p in o["parcels"]):
            seen.clear()
            client.get(_url(row["truck_id"], "outages", o["outage_id"], "cost"))
            for p in o["parcels"]:
                if p["shipment_id"] not in seen:
                    assert p["flagged"]
                    continue
                got, dep = seen[p["shipment_id"]], net.by_id[p["leg_id"]].dep
                legs = st.ships[p["shipment_id"]].planned_legs.split(";")
                i = legs.index(p["leg_id"])
                assert got.hub == p["from_hub"] and got.legs == tuple(legs[i:])
                if p["on_board"] and dep <= 36:
                    assert got.at_hub_h == pytest.approx(37 + (37 - dep))
                    on_road += 1
                elif i and legs[i - 1] in net.by_id:
                    assert got.at_hub_h == net.by_id[legs[i - 1]].arr
                    waiting += 1
        client.post(_url(row["truck_id"], "outages", o["outage_id"], "end"))
    assert on_road and waiting


def test_outage_cost_moves_an_accepted_recovery_too(client):
    plan_id, choice, truck = _piggyback_choice(client)
    ship, base = choice["shipment_id"], f"/scenarios/{SID}"
    o = _off(client, truck, 36, 140).json()["outages"][0]
    without = client.get(_url(truck, "outages", o["outage_id"], "cost")).json()
    client.post(_url(truck, "outages", o["outage_id"], "end"))
    accept = {"shipment_id": ship, "action": "ACCEPT", "plan_id": plan_id}
    assert client.post(f"{base}/decisions", json=accept).status_code == 201
    o = _off(client, truck, 36, 140).json()["outages"][0]
    c = client.get(_url(truck, "outages", o["outage_id"], "cost")).json()
    assert c["parcels"] == without["parcels"] + 1
    assert client.get(f"{base}/shipments/{ship}").json()["decision"]["action"] == "ACCEPT"  # still booked as it was
    client.post(f"{base}/decisions", json={"shipment_id": ship, "action": "REVOKE"})
    client.post(_url(truck, "outages", o["outage_id"], "end"))


def test_bad_outages_are_refused(client):
    truck = client.get(_url()).json()[0]["truck_id"]
    assert _off(client, truck, 10, 50).status_code == 422           # in the past
    assert _off(client, truck, 50, 50).status_code == 422
    assert _off(client, truck, 50, 40).status_code == 422
    assert _off(client, truck, 40, 50, reason="x" * 201).status_code == 422
    assert _off(client, "V9999", 40, 50).status_code == 404
    first = _off(client, truck, 40, 50).json()["outages"][0]["outage_id"]
    assert _off(client, truck, 49, 60).status_code == 409           # overlaps
    second = _off(client, truck, 50, 60)                             # straight after is fine
    assert second.status_code == 201 and len(second.json()["outages"]) == 2
    other = client.get(_url()).json()[1]["truck_id"]
    assert client.post(_url(other, "outages", first, "end")).status_code == 404  # another truck's
    for o in second.json()["outages"]:
        assert client.post(_url(truck, "outages", o["outage_id"], "end")).status_code == 200


def test_viewers_can_look_but_not_touch(client, make_user):
    v = TestClient(client.app)
    v.post("/auth/login", json={"username": "truck-viewer", "password": make_user("truck-viewer", "viewer")})
    truck = v.get(_url()).json()[0]["truck_id"]
    assert v.get(_url(truck)).status_code == 200
    assert _off(v, truck, 40, 50).status_code == 403
    assert v.post(_url(truck, "outages", 1, "end")).status_code == 403
    assert TestClient(client.app).get(_url()).status_code == 401


def test_an_outage_waits_for_an_accept_in_progress(client):
    """An outage can't slip in between an accept's check and its commit: it would then stop a
    recovery that was booked without anyone being told."""
    s = client.app.state.store
    plan_id, choice, truck = _piggyback_choice(client)
    ship = choice["shipment_id"]
    option = s.repo.plan_choices(SID, int(plan_id[1:]), ship)[0]
    checking, recorded, slipped_in, out = threading.Event(), threading.Event(), [], []

    def report():
        checking.wait(10)
        out.append(s.take_off_road(SID, truck, 36, 140, "", "race"))
        recorded.set()

    def off_road(outages):  # runs inside the accept's transaction
        checking.set()
        slipped_in.append(recorded.wait(1.0))
        return []

    t = threading.Thread(target=report)
    t.start()
    s.repo.decide(SID, ship, "ACCEPT", option, off_road=off_road)
    t.join(timeout=20)
    assert slipped_in == [False] and recorded.is_set()
    # Recorded just after, so it lists the recovery it stops.
    hit = s.affected(SID, 2.0)[out[0].outage_id]
    assert ship in {p["shipment_id"] for p in hit if p["booked_by"] == "RECOVERY"}
    # The other way round, the accept is refused.
    s.decide(SID, ship, "REVOKE", None, None, "", "race", 2.0)
    with pytest.raises(TruckOffRoad):
        s.decide(SID, ship, "ACCEPT", plan_id, None, "", "race", 2.0)
    s.back_on_road(SID, truck, out[0].outage_id, "race")


def test_older_scenarios_get_the_same_trucks(client, pg_url):
    """A scenario saved before migration 008 has no trucks until the API next starts."""
    r = Repo(pg_url, max_size=2)
    try:
        want = (r.trucks(SID), r.trip_trucks(SID))
        with psycopg.connect(pg_url, autocommit=True) as conn:
            conn.execute("DELETE FROM trucks WHERE scenario_id = %s", (SID,))
        assert r.trucks(SID) == [] and r.trip_trucks(SID) == {}
        assert r.backfill_trucks() == 1 and r.backfill_trucks() == 0
        assert (r.trucks(SID), r.trip_trucks(SID)) == want
    finally:
        r.close()
