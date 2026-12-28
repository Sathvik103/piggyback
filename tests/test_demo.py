"""Demo mode: guests in private sandboxes (real Postgres)."""

import time

import psycopg
import pytest
from fastapi.testclient import TestClient

from api import create_app
from api.demo import DemoSettings, client_ip
from db import Repo

TEMPLATE = "demo-tpl"


@pytest.fixture(scope="module")
def demo(pg_url, make_user, monkeypatch_module):
    creds = make_user("demo-op")
    r = Repo(pg_url, max_size=1)
    r.delete_scenario(TEMPLATE)
    r.delete_scenario("other-1")
    r.close()
    monkeypatch_module.setenv("PIGGYBACK_DEMO_TEMPLATE", TEMPLATE)
    monkeypatch_module.setenv("PIGGYBACK_DEMO_PER_IP", "100")
    with TestClient(create_app(pg_url)) as op:
        assert op.post("/auth/login", json={"username": "demo-op", "password": creds}).status_code == 200
        # The server builds the template (and its first plan) in the background on startup.
        for _ in range(240):
            r = op.get(f"/scenarios/{TEMPLATE}/plans")
            if r.status_code == 200 and r.json():
                break
            time.sleep(0.5)
        assert r.json()[0]["plan_id"] == "p1"
        assert op.post("/scenarios", json={"scenario_id": "other-1", "seed": 5, "n_shipments": 300}).status_code == 201
        yield op, pg_url


@pytest.fixture(scope="module")
def monkeypatch_module():
    mp = pytest.MonkeyPatch()
    yield mp
    mp.undo()


def _guest(op_client) -> TestClient:
    c = TestClient(op_client.app)
    r = c.post("/auth/guest")
    assert r.status_code == 201, r.text
    return c


def test_config_says_whether_the_demo_is_on(demo):
    op, _ = demo
    assert op.get("/auth/config").json() == {"demo": True, "demo_hours": 2.0}


def test_a_guest_gets_a_private_working_copy(demo):
    op, _ = demo
    g = _guest(op)
    me = g.get("/auth/me").json()
    sid = me["sandbox"]
    assert me["role"] == "guest" and sid.startswith("g-")
    # Sees only their sandbox, which starts with the template's plan and flags.
    assert [s["scenario_id"] for s in g.get("/scenarios").json()] == [sid]
    assert g.get(f"/scenarios/{sid}/plans").json()[0]["plan_id"] == "p1"
    queue = g.get(f"/scenarios/{sid}/detections", params={"status": "open"}).json()
    assert queue["open"] == op.get(f"/scenarios/{TEMPLATE}/detections", params={"status": "open"}).json()["open"] > 0
    # Can work it like an operator; the template is untouched.
    ship = next(d["shipment_id"] for d in queue["items"] if d["kind"] != "AT_RISK")
    assert g.post(f"/scenarios/{sid}/decisions", json={"shipment_id": ship, "action": "DISMISS"}).status_code == 201
    assert ship in g.get(f"/scenarios/{sid}/decisions").json().__str__()
    assert all(d["shipment_id"] != ship for d in op.get(f"/scenarios/{TEMPLATE}/decisions").json())
    assert g.post(f"/scenarios/{sid}/plans", json={"solver": "greedy"}).status_code == 201
    # Operators don't see sandboxes in their list.
    assert sid not in {s["scenario_id"] for s in op.get("/scenarios").json()}


def test_a_guests_broken_truck_stays_in_their_copy(demo):
    op, _ = demo
    a, b = _guest(op), _guest(op)
    sa, sb = (g.get("/auth/me").json()["sandbox"] for g in (a, b))
    trucks = a.get(f"/scenarios/{sa}/trucks").json()
    assert trucks == op.get(f"/scenarios/{TEMPLATE}/trucks").json()  # the template's fleet
    plan = a.get(f"/scenarios/{sa}/plans/p1", params={"mode": "PIGGYBACK"}).json()["choices"][0]
    truck = op.app.state.store.fleet(sa).truck_of[plan["legs"][0].rsplit("-", 1)[0]]
    r = a.post(f"/scenarios/{sa}/trucks/{truck}/outages", json={"from_h": 36, "until_h": 100})
    assert r.status_code == 201, r.text

    def p1(client, sid):
        cs = client.get(f"/scenarios/{sid}/plans/p1").json()["choices"]
        return next(c for c in cs if c["shipment_id"] == plan["shipment_id"])["off_road"]

    assert p1(a, sa) == [r.json()["plate"]]
    assert p1(b, sb) == [] and p1(op, TEMPLATE) == []
    assert b.get(f"/scenarios/{sb}/trucks").json() == trucks
    assert b.post(f"/scenarios/{sa}/trucks/{truck}/outages", json={"from_h": 101, "until_h": 102}).status_code == 404


def test_a_guest_cannot_reach_anything_else(demo):
    op, _ = demo
    g = _guest(op)
    for path in (f"/scenarios/{TEMPLATE}", "/scenarios/other-1/detections", f"/scenarios/{TEMPLATE}/decisions"):
        assert g.get(path).status_code == 404, path
    other = _guest(op).get("/auth/me").json()["sandbox"]
    assert g.get(f"/scenarios/{other}/detections").status_code == 404  # nor another guest's sandbox
    assert g.post("/scenarios", json={"scenario_id": "mine", "seed": 1}).status_code == 403
    assert g.post("/auth/login", json={"username": g.get("/auth/me").json()["username"],
                                       "password": "!"}).status_code == 401  # no password sign-in


def test_sandboxes_expire_with_their_guest(demo):
    op, url = demo
    g = _guest(op)
    sid = g.get("/auth/me").json()["sandbox"]
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("UPDATE demo_sandboxes SET expires_at = now() - interval '1 second' WHERE scenario_id = %s",
                     (sid,))
    r = Repo(url, max_size=1)
    try:
        assert r.expire_sandboxes() >= 1
        assert not r.exists(sid) and r.sandbox_template(sid) is None
    finally:
        r.close()
    assert g.get("/auth/me").status_code == 401


def test_new_sandboxes_are_limited_per_address(demo, monkeypatch):
    _, url = demo
    monkeypatch.setenv("PIGGYBACK_DEMO_PER_IP", "2")
    with TestClient(create_app(url)) as c:
        assert [c.post("/auth/guest").status_code for _ in range(3)] == [201, 201, 429]


def test_a_fresh_server_builds_its_demo_template(pg_url, monkeypatch):
    r = Repo(pg_url, max_size=1)
    r.delete_scenario("demo-fresh")
    r.close()
    monkeypatch.setenv("PIGGYBACK_DEMO_TEMPLATE", "demo-fresh")
    monkeypatch.setenv("PIGGYBACK_DEMO_PER_IP", "100")
    with TestClient(create_app(pg_url)) as c:
        # The server answers at once and builds the template in the background.
        assert c.get("/health").status_code == 200
        for _ in range(240):
            g = c.post("/auth/guest")
            if g.status_code != 503:
                break
            assert "warming up" in g.json()["detail"]
            time.sleep(0.5)
        assert g.status_code == 201, g.text
        sid = g.json()["sandbox"]
        assert [p["plan_id"] for p in c.get(f"/scenarios/{sid}/plans").json()] == ["p1"]


def test_demo_is_off_without_a_template(pg_url, monkeypatch):
    monkeypatch.delenv("PIGGYBACK_DEMO_TEMPLATE", raising=False)
    with TestClient(create_app(pg_url)) as c:
        assert c.get("/auth/config").json()["demo"] is False
        assert c.post("/auth/guest").status_code == 404


def test_client_address_comes_from_the_proxy_only_when_trusted():
    class Req:
        headers = {"x-forwarded-for": "203.0.113.7, 10.0.0.2"}

        class client:  # noqa: N801
            host = "10.0.0.2"

    assert client_ip(Req, trust_proxy=True) == "203.0.113.7"
    assert client_ip(Req, trust_proxy=False) == "10.0.0.2"
    assert not DemoSettings(template=None).enabled
