"""Postgres repository: scenarios, the operator view, plans and decisions.

The API talks to Postgres only through this class. Writes that can conflict
(accepting a recovery onto shared spare capacity) lock the legs involved, in
leg_id order, so concurrent approvals serialise instead of overbooking a truck.
"""

from __future__ import annotations

import hashlib
import os
import secrets
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, fields
from urllib.parse import urlsplit, urlunsplit

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from detection.view import OperatorView
from recovery.optimizer import Plan
from recovery.options import RecoveryOption
from recovery.outages import TruckOutage
from simulator.export import TABLES, TRUTH_TABLES, summary
from simulator.models import Corridor, Hub, Scenario, Trip, TripDelay, TruthRecord, column_names
from simulator.trucks import Truck, assign_trucks

from .passwords import hash_password, verify_dummy, verify_password


def direct_url(url: str) -> str:
    """Neon's pooled endpoint with the pooler taken out.

    The API holds a LISTEN connection for live updates. Neon's pooler (PgBouncer in
    transaction mode) accepts the LISTEN and then drops it, so notifications never
    arrive and nothing reports an error. The direct endpoint is the same host without
    "-pooler" in its first label; any other URL is returned unchanged.
    """
    parts = urlsplit(url)
    host = parts.hostname or ""
    first, _, rest = host.partition(".")
    if not (first.endswith("-pooler") and rest.endswith("neon.tech")):
        return url
    userinfo, at, hostport = parts.netloc.rpartition("@")   # touch the host, never the password
    hostport = hostport.replace(first, first.removesuffix("-pooler"), 1)
    return urlunsplit(parts._replace(netloc=f"{userinfo}{at}{hostport}"))


# Neon also sets DATABASE_URL_UNPOOLED to the direct endpoint; it wins when present.
DEFAULT_URL = direct_url(os.environ.get("DATABASE_URL_UNPOOLED") or os.environ.get("DATABASE_URL")
                         or "postgresql://piggyback:piggyback@localhost:5433/piggyback")

ACCEPT, DISMISS, REVOKE = "ACCEPT", "DISMISS", "REVOKE"
ROLES = ("operator", "viewer")   # accounts an administrator creates; guests come from demo sandboxes
# What a demo sandbox copies from its template: what its own plans and decisions refer to
# (decisions lock trip legs and point at shipments). Everything else is read from the template.
SANDBOX_TABLES = ("hubs", "lanes", "corridors", "trips", "trip_legs", "trucks", "trip_trucks", "shipments", "plans",
                  "plan_choices")
SESSION_HOURS = 12
_OPTION_COLS = [f.name for f in fields(RecoveryOption)]


class CapacityConflict(Exception):
    """Accepting this option would overbook one or more legs."""

    def __init__(self, legs: list[str]):
        super().__init__(f"not enough spare capacity on {', '.join(legs)}")
        self.legs = legs


class TruckOffRoad(Exception):
    """This option rides a truck that has been taken off the road."""

    def __init__(self, plates: list[str]):
        super().__init__(f"{', '.join(plates)} is off the road; pick another option")
        self.plates = plates


class OutageConflict(Exception):
    """The truck is already off the road during that time."""


class Repo:
    def __init__(self, conninfo: str = DEFAULT_URL, min_size: int = 1, max_size: int = 8):
        self.pool = ConnectionPool(conninfo, min_size=min_size, max_size=max_size, open=True)

    def close(self) -> None:
        self.pool.close()

    # ------------------------------------------------------------------ scenarios

    def scenarios(self) -> list[dict]:
        with self.pool.connection() as conn:
            rows = conn.execute("SELECT scenario_id, summary FROM scenarios WHERE scenario_id NOT IN "
                                "(SELECT scenario_id FROM demo_sandboxes) ORDER BY scenario_id").fetchall()
        return [{"scenario_id": sid, **s} for sid, s in rows]

    def scenario(self, sid: str) -> dict | None:
        with self.pool.connection() as conn:
            row = conn.execute("SELECT summary FROM scenarios WHERE scenario_id = %s", (sid,)).fetchone()
        return None if row is None else {"scenario_id": sid, **row[0]}

    def exists(self, sid: str) -> bool:
        with self.pool.connection() as conn:
            return conn.execute("SELECT 1 FROM scenarios WHERE scenario_id = %s", (sid,)).fetchone() is not None

    def save_scenario(self, sid: str, sc: Scenario) -> dict:
        """Insert a whole scenario in one transaction (COPY per table)."""
        s = summary(sc)
        with self.pool.connection() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO scenarios (scenario_id, seed, start_at, now_h, horizon_h, config, summary) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (sid, sc.config.seed, sc.config.start_at, sc.config.now_h, sc.config.horizon_h,
                 Jsonb(asdict(sc.config)), Jsonb(s)))
            with conn.cursor() as cur:
                for table, (cls, attr) in TABLES.items():
                    cols = column_names(cls)
                    with cur.copy(f"COPY {table} (scenario_id, {', '.join(cols)}) FROM STDIN") as cp:
                        for row in getattr(sc, attr):
                            cp.write_row([sid, *(getattr(row, c) for c in cols)])
            conn.execute("UPDATE hubs SET geom = ST_SetSRID(ST_MakePoint(lon, lat), 4326)::geography "
                         "WHERE scenario_id = %s", (sid,))
            conn.execute("""UPDATE lanes l
                            SET geom = ST_MakeLine(f.geom::geometry, t.geom::geometry)::geography
                            FROM hubs f, hubs t
                            WHERE l.scenario_id = %s AND f.scenario_id = l.scenario_id AND t.scenario_id = l.scenario_id
                              AND f.hub_id = l.from_hub AND t.hub_id = l.to_hub""", (sid,))
            self._insert_trucks(conn, sid, sc.hubs, sc.corridors, sc.trips)
        return s

    def delete_scenario(self, sid: str) -> bool:
        with self.pool.connection() as conn:
            return conn.execute("DELETE FROM scenarios WHERE scenario_id = %s", (sid,)).rowcount > 0

    def view(self, sid: str) -> OperatorView | None:
        with self.pool.connection() as conn:
            row = conn.execute("SELECT now_h FROM scenarios WHERE scenario_id = %s", (sid,)).fetchone()
            if row is None:
                return None
            data = {}
            for table, (cls, attr) in TABLES.items():
                if table in TRUTH_TABLES:
                    continue
                cols = column_names(cls)
                rows = conn.execute(f"SELECT {', '.join(cols)} FROM {table} WHERE scenario_id = %s "
                                    f"ORDER BY {cols[0]}", (sid,)).fetchall()
                data[attr] = [cls(*r) for r in rows]
        return OperatorView(row[0], data["hubs"], data["lanes"], data["corridors"], data["trips"],
                            data["legs"], data["shipments"], data["scans"], data["disruptions"])

    def truth(self, sid: str) -> tuple[list[TruthRecord], dict[str, TripDelay]]:
        cols = column_names(TruthRecord)
        dcols = column_names(TripDelay)
        with self.pool.connection() as conn:
            truth = [TruthRecord(*r) for r in conn.execute(
                f"SELECT {', '.join(cols)} FROM sim_truth WHERE scenario_id = %s ORDER BY shipment_id", (sid,))]
            delays = {r[0]: TripDelay(*r) for r in conn.execute(
                f"SELECT {', '.join(dcols)} FROM sim_trip_delays WHERE scenario_id = %s", (sid,))}
        return truth, delays

    # ------------------------------------------------------------------ trucks

    def _insert_trucks(self, conn, sid: str, hubs: list[Hub], corridors: list[Corridor], trips: list[Trip]) -> None:
        trucks, by_trip = assign_trucks(hubs, corridors, trips)
        cols = [f.name for f in fields(Truck)]
        with conn.cursor() as cur:
            with cur.copy(f"COPY trucks (scenario_id, {', '.join(cols)}) FROM STDIN") as cp:
                for t in trucks:
                    cp.write_row([sid, *(getattr(t, c) for c in cols)])
            with cur.copy("COPY trip_trucks (scenario_id, trip_id, truck_id) FROM STDIN") as cp:
                for trip_id, truck_id in by_trip.items():
                    cp.write_row([sid, trip_id, truck_id])

    def backfill_trucks(self) -> int:
        """Give scenarios saved before migration 008 their trucks. Safe to run at every start
        and from several processes at once; returns how many scenarios it filled in."""
        missing = ("SELECT s.scenario_id FROM scenarios s "
                   "WHERE NOT EXISTS (SELECT 1 FROM trucks t WHERE t.scenario_id = s.scenario_id) "
                   "AND NOT EXISTS (SELECT 1 FROM demo_sandboxes b WHERE b.scenario_id = s.scenario_id "
                   "AND b.expires_at <= now()) ORDER BY 1")
        with self.pool.connection() as conn:
            todo = [r[0] for r in conn.execute(missing)]
        n = 0
        for sid in todo:
            with self.pool.connection() as conn, conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(hashtext('trucks:' || %s))", (sid,))
                if conn.execute("SELECT 1 FROM trucks WHERE scenario_id = %s LIMIT 1", (sid,)).fetchone():
                    continue  # another process got here first
                data = []
                for table, cls in (("hubs", Hub), ("corridors", Corridor), ("trips", Trip)):
                    rows = conn.execute(f"SELECT {', '.join(column_names(cls))} FROM {table} WHERE scenario_id = %s",
                                        (sid,)).fetchall()
                    data.append([cls(*r) for r in rows])
                self._insert_trucks(conn, sid, *data)
                n += 1
        return n

    def trucks(self, sid: str) -> list[Truck]:
        with self.pool.connection() as conn:
            return [Truck(*r) for r in conn.execute(
                f"SELECT {', '.join(f.name for f in fields(Truck))} FROM trucks WHERE scenario_id = %s "
                "ORDER BY truck_id", (sid,))]

    def trip_trucks(self, sid: str) -> dict[str, str]:
        """trip_id -> truck_id."""
        with self.pool.connection() as conn:
            return dict(conn.execute("SELECT trip_id, truck_id FROM trip_trucks WHERE scenario_id = %s",
                                     (sid,)).fetchall())

    def outages(self, sid: str) -> tuple[TruckOutage, ...]:
        """Outages in force (not ended early), oldest first."""
        with self.pool.connection() as conn:
            return _outages(conn, sid)

    def add_outage(self, sid: str, truck_id: str, from_h: float, until_h: float, reason: str,
                   reported_by: str) -> TruckOutage:
        with self.pool.connection() as conn, conn.transaction():
            # Alone with this scenario's trucks: no accept can slip in between (see `decide`).
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('trucks:' || %s))", (sid,))
            if conn.execute("SELECT 1 FROM trucks WHERE scenario_id = %s AND truck_id = %s",
                            (sid, truck_id)).fetchone() is None:
                raise LookupError(truck_id)
            if any(o.truck_id == truck_id and o.from_h < until_h and from_h < o.until_h for o in _outages(conn, sid)):
                raise OutageConflict("this truck is already off the road during that time")
            row = conn.execute(
                "INSERT INTO truck_outages (scenario_id, truck_id, from_h, until_h, reason, reported_by) "
                "VALUES (%s, %s, %s, %s, %s, %s) RETURNING outage_id, reported_at",
                (sid, truck_id, from_h, until_h, reason, reported_by)).fetchone()
        return TruckOutage(row[0], truck_id, from_h, until_h, reason, reported_by, row[1].isoformat())

    def end_outage(self, sid: str, truck_id: str, outage_id: int, ended_by: str) -> bool:
        """Put the truck back on the road. False if there is no such outage in force."""
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('trucks:' || %s))", (sid,))
            return conn.execute(
                "UPDATE truck_outages SET ended_at = now(), ended_by = %s "
                "WHERE scenario_id = %s AND truck_id = %s AND outage_id = %s AND ended_at IS NULL",
                (ended_by, sid, truck_id, outage_id)).rowcount > 0

    # ------------------------------------------------------------------ capacity

    def holds(self, sid: str) -> dict[str, tuple[float, float]]:
        out: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
        with self.pool.connection() as conn:
            for leg, kg, m3 in conn.execute(
                    "SELECT leg_id, sum(kg), sum(m3) FROM capacity_holds WHERE scenario_id = %s GROUP BY leg_id",
                    (sid,)):
                out[leg] = [kg, m3]
        return {k: (v[0], v[1]) for k, v in out.items()}

    def residual_capacity(self, sid: str, view: OperatorView) -> dict[str, tuple[float, float]]:
        """Spare capacity per leg minus what accepted recoveries already hold."""
        held = self.holds(sid)
        return {l.leg_id: (l.spare_kg - held.get(l.leg_id, (0, 0))[0],
                           l.spare_m3 - held.get(l.leg_id, (0, 0))[1]) for l in view.legs}

    # ------------------------------------------------------------------ plans

    def save_plan(self, sid: str, plan: Plan, grace_h: float, options_considered: int) -> int:
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('plans:' || %s))", (sid,))
            plan_no = conn.execute("SELECT coalesce(max(plan_no), 0) + 1 FROM plans WHERE scenario_id = %s",
                                   (sid,)).fetchone()[0]
            conn.execute(
                "INSERT INTO plans (scenario_id, plan_no, solver, grace_h, status, objective_inr, solve_s, stats, "
                "options_considered) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (sid, plan_no, plan.solver, grace_h, plan.status, plan.objective_inr, plan.solve_s,
                 Jsonb(plan.stats), options_considered))
            with conn.cursor() as cur, cur.copy(
                    f"COPY plan_choices (scenario_id, plan_no, {', '.join(_OPTION_COLS)}) FROM STDIN") as cp:
                for o in sorted(plan.chosen.values(), key=lambda o: o.shipment_id):
                    cp.write_row([sid, plan_no, *(list(v) if isinstance(v, tuple) else v
                                                  for v in (getattr(o, c) for c in _OPTION_COLS))])
        return plan_no

    def plans(self, sid: str) -> list[dict]:
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            plans = cur.execute(
                "SELECT plan_no, solver, grace_h, status, objective_inr, solve_s, stats, options_considered, "
                "created_at FROM plans WHERE scenario_id = %s ORDER BY plan_no", (sid,)).fetchall()
            by_plan: dict[int, list[dict]] = defaultdict(list)
            for r in cur.execute(
                    "SELECT plan_no, mode, count(*) AS n, sum(cost_inr) AS cost FROM plan_choices "
                    "WHERE scenario_id = %s GROUP BY plan_no, mode ORDER BY plan_no, mode", (sid,)).fetchall():
                by_plan[r["plan_no"]].append(r)
        for p in plans:
            rows = by_plan[p["plan_no"]]
            p["created_at"] = p["created_at"].isoformat()
            p["shipments"] = sum(r["n"] for r in rows)
            p["cost_inr"] = round(sum(r["cost"] for r in rows))
            p["by_mode"] = {r["mode"]: r["n"] for r in rows}
        return plans

    def plan(self, sid: str, plan_no: int) -> dict | None:
        for p in self.plans(sid):
            if p["plan_no"] == plan_no:
                p["choices"] = self.plan_choices(sid, plan_no)
                return p
        return None

    def plan_choices(self, sid: str, plan_no: int, shipment_id: str | None = None) -> list[RecoveryOption]:
        q = f"SELECT {', '.join(_OPTION_COLS)} FROM plan_choices WHERE scenario_id = %s AND plan_no = %s"
        args: list = [sid, plan_no]
        if shipment_id is not None:
            q += " AND shipment_id = %s"
            args.append(shipment_id)
        with self.pool.connection() as conn:
            rows = conn.execute(q + " ORDER BY shipment_id", args).fetchall()
        return [_option(r) for r in rows]

    def choices_for_shipment(self, sid: str, shipment_id: str) -> list[tuple[int, RecoveryOption]]:
        """Every plan's choice for one shipment, oldest plan first (one query)."""
        with self.pool.connection() as conn:
            rows = conn.execute(
                f"SELECT plan_no, {', '.join(_OPTION_COLS)} FROM plan_choices "
                "WHERE scenario_id = %s AND shipment_id = %s ORDER BY plan_no", (sid, shipment_id)).fetchall()
        return [(r[0], _option(r[1:])) for r in rows]

    # ------------------------------------------------------------------ users and sessions

    def add_user(self, username: str, display_name: str, role: str, password: str) -> None:
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        with self.pool.connection() as conn:
            conn.execute("INSERT INTO users (username, display_name, role, password_hash) VALUES (%s, %s, %s, %s)",
                         (username, display_name, role, hash_password(password)))

    def set_password(self, username: str, password: str) -> bool:
        """Also signs the user out everywhere."""
        with self.pool.connection() as conn, conn.transaction():
            n = conn.execute("UPDATE users SET password_hash = %s WHERE username = %s",
                             (hash_password(password), username)).rowcount
            conn.execute("DELETE FROM sessions WHERE username = %s", (username,))
        return n > 0

    def set_user(self, username: str, *, role: str | None = None, disabled: bool | None = None,
                 display_name: str | None = None) -> bool:
        if role is not None and role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        with self.pool.connection() as conn, conn.transaction():
            n = conn.execute(
                "UPDATE users SET role = coalesce(%s, role), disabled = coalesce(%s, disabled), "
                "display_name = coalesce(%s, display_name) WHERE username = %s",
                (role, disabled, display_name, username)).rowcount
            if disabled:
                conn.execute("DELETE FROM sessions WHERE username = %s", (username,))
        return n > 0

    def remove_user(self, username: str) -> bool:
        with self.pool.connection() as conn:
            return conn.execute("DELETE FROM users WHERE username = %s", (username,)).rowcount > 0

    def users(self) -> list[dict]:
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            return cur.execute("SELECT username, display_name, role, disabled, created_at FROM users "
                               "ORDER BY username").fetchall()

    def authenticate(self, username: str, password: str) -> dict | None:
        """The user if the password is right and the account is enabled. Takes about as
        long for an unknown username as for a wrong password."""
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            row = cur.execute("SELECT username, display_name, role, password_hash, disabled FROM users "
                              "WHERE username = %s", (username,)).fetchone()
        if row is None or row["role"] == "guest":  # guests have no password; they come in through the demo
            return verify_dummy(password) or None
        if not verify_password(password, row["password_hash"]) or row["disabled"]:
            return None
        return {k: row[k] for k in ("username", "display_name", "role")}

    def create_session(self, username: str, hours: float = SESSION_HOURS) -> str:
        """A new random token; only its hash is stored."""
        token = secrets.token_urlsafe(32)
        with self.pool.connection() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at < now()")
            conn.execute("INSERT INTO sessions (token_sha256, username, expires_at) "
                         "VALUES (%s, %s, now() + make_interval(secs => %s))",
                         (_token_hash(token), username, hours * 3600))
        return token

    def session_user(self, token: str) -> dict | None:
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            return cur.execute(
                "SELECT u.username, u.display_name, u.role, b.scenario_id AS sandbox, b.expires_at "
                "FROM sessions s JOIN users u USING (username) LEFT JOIN demo_sandboxes b USING (username) "
                "WHERE s.token_sha256 = %s AND s.expires_at > now() AND NOT u.disabled",
                (_token_hash(token),)).fetchone()

    # ------------------------------------------------------------------ demo sandboxes

    def _columns(self, conn, table: str) -> list[str]:
        return [r[0] for r in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = %s ORDER BY ordinal_position", (table,))]

    def create_sandbox(self, template: str, hours: float) -> tuple[str, str]:
        """A private copy of `template` for one guest, and that guest's session token.
        Copies only SANDBOX_TABLES (a few thousand rows), in one transaction."""
        sid = "g-" + secrets.token_hex(6)
        token = secrets.token_urlsafe(32)
        with self.pool.connection() as conn, conn.transaction():
            if conn.execute("SELECT 1 FROM scenarios WHERE scenario_id = %s", (template,)).fetchone() is None:
                raise LookupError(f"demo template {template!r} doesn't exist")
            conn.execute("INSERT INTO users (username, display_name, role, password_hash) "
                         "VALUES (%s, 'Guest', 'guest', '!')", (sid,))  # '!' never verifies
            conn.execute("INSERT INTO scenarios (scenario_id, seed, start_at, now_h, horizon_h, config, summary) "
                         "SELECT %s, seed, start_at, now_h, horizon_h, config, summary FROM scenarios "
                         "WHERE scenario_id = %s", (sid, template))
            for table in SANDBOX_TABLES:
                cols = self._columns(conn, table)
                select = ", ".join("%s" if c == "scenario_id" else c for c in cols)
                conn.execute(f"INSERT INTO {table} ({', '.join(cols)}) SELECT {select} FROM {table} "
                             "WHERE scenario_id = %s", (sid, template))
            conn.execute("INSERT INTO demo_sandboxes (scenario_id, template, username, expires_at) "
                         "VALUES (%s, %s, %s, now() + make_interval(secs => %s))", (sid, template, sid, hours * 3600))
            conn.execute("INSERT INTO sessions (token_sha256, username, expires_at) "
                         "VALUES (%s, %s, now() + make_interval(secs => %s))", (_token_hash(token), sid, hours * 3600))
        return sid, token

    def sandbox_template(self, sid: str) -> str | None:
        """The template a sandbox was copied from, or None if `sid` isn't a sandbox."""
        with self.pool.connection() as conn:
            row = conn.execute("SELECT template FROM demo_sandboxes WHERE scenario_id = %s", (sid,)).fetchone()
        return row[0] if row else None

    def active_sandboxes(self) -> int:
        with self.pool.connection() as conn:
            return conn.execute("SELECT count(*) FROM demo_sandboxes WHERE expires_at > now()").fetchone()[0]

    def expire_sandboxes(self) -> int:
        """Delete expired sandboxes (everything they wrote cascades) and their guests."""
        with self.pool.connection() as conn, conn.transaction():
            gone = conn.execute(
                "DELETE FROM scenarios WHERE scenario_id IN "
                "(SELECT scenario_id FROM demo_sandboxes WHERE expires_at <= now())").rowcount
            conn.execute("DELETE FROM users WHERE role = 'guest' AND username NOT IN "
                         "(SELECT username FROM demo_sandboxes)")
        return gone

    def end_session(self, token: str) -> None:
        with self.pool.connection() as conn:
            conn.execute("DELETE FROM sessions WHERE token_sha256 = %s", (_token_hash(token),))

    # ------------------------------------------------------------------ decisions

    def decide(self, sid: str, shipment_id: str, action: str, option: RecoveryOption | None = None,
               plan_no: int | None = None, note: str = "", decided_by: str = "operator",
               off_road: Callable[[tuple[TruckOutage, ...]], list[str]] | None = None) -> dict:
        """`off_road`: given the outages in force, the number plates that stop this option from
        running. Asked inside the transaction, so an accept and an outage can't cross."""
        if (action == ACCEPT) != (option is not None):
            raise ValueError("ACCEPT needs an option; DISMISS and REVOKE take none")
        with self.pool.connection() as conn, conn.transaction():
            # One decision at a time per shipment.
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s || ':' || %s))", (sid, shipment_id))
            current = conn.execute(
                "SELECT action FROM current_decisions WHERE scenario_id = %s AND shipment_id = %s",
                (sid, shipment_id)).fetchone()
            if action == REVOKE and (current is None or current[0] == REVOKE):
                raise LookupError(f"{shipment_id} has no decision in force to revoke")
            if option is not None and option.legs and off_road is not None:
                # Shared: accepts don't wait for each other here, only for an outage being recorded.
                conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext('trucks:' || %s))", (sid,))
                plates = off_road(_outages(conn, sid))
                if plates:
                    raise TruckOffRoad(plates)
            if option is not None and option.capacity_legs:
                legs = sorted(set(option.capacity_legs))
                # Lock the legs (in a fixed order, so concurrent approvals can't deadlock).
                spare = {l: (kg, m3) for l, kg, m3 in conn.execute(
                    "SELECT leg_id, spare_kg, spare_m3 FROM trip_legs WHERE scenario_id = %s AND leg_id = ANY(%s) "
                    "ORDER BY leg_id FOR UPDATE", (sid, legs))}
                held = {l: (kg, m3) for l, kg, m3 in conn.execute(
                    "SELECT leg_id, sum(kg), sum(m3) FROM capacity_holds "
                    "WHERE scenario_id = %s AND leg_id = ANY(%s) AND shipment_id <> %s GROUP BY leg_id",
                    (sid, legs, shipment_id))}
                short = [l for l in legs
                         if spare[l][0] - held.get(l, (0, 0))[0] < option.weight_kg - 1e-9
                         or spare[l][1] - held.get(l, (0, 0))[1] < option.volume_m3 - 1e-9]
                if short:
                    raise CapacityConflict(short)
            row = conn.execute(
                "INSERT INTO decisions (scenario_id, shipment_id, action, plan_no, option, note, decided_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING decision_id, decided_at",
                (sid, shipment_id, action, plan_no, Jsonb(asdict(option)) if option else None, note,
                 decided_by)).fetchone()
        return {"decision_id": row[0], "decided_at": row[1].isoformat(), "scenario_id": sid,
                "shipment_id": shipment_id, "action": action, "plan_no": plan_no,
                "option": asdict(option) if option else None, "note": note, "decided_by": decided_by}

    def decided_actions(self, sid: str) -> dict[str, str]:
        """shipment_id -> action in force (ACCEPT / DISMISS): a light read for queue views."""
        with self.pool.connection() as conn:
            return dict(conn.execute("SELECT shipment_id, action FROM current_decisions "
                                     "WHERE scenario_id = %s AND action <> %s", (sid, REVOKE)).fetchall())

    def decision(self, sid: str, shipment_id: str) -> dict | None:
        """The decision in force for one shipment (None if none, or revoked)."""
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            r = cur.execute(
                "SELECT decision_id, shipment_id, action, plan_no, option, note, decided_by, decided_at "
                "FROM current_decisions WHERE scenario_id = %s AND shipment_id = %s AND action <> %s",
                (sid, shipment_id, REVOKE)).fetchone()
        if r:
            r["decided_at"] = r["decided_at"].isoformat()
        return r

    def decisions(self, sid: str, in_force_only: bool = True) -> list[dict]:
        src = "current_decisions" if in_force_only else "decisions"
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            rows = cur.execute(
                f"SELECT decision_id, shipment_id, action, plan_no, option, note, decided_by, decided_at "
                f"FROM {src} WHERE scenario_id = %s {'AND action <> %s' if in_force_only else ''} "
                f"ORDER BY decision_id", (sid, REVOKE) if in_force_only else (sid,)).fetchall()
        for r in rows:
            r["decided_at"] = r["decided_at"].isoformat()
        return rows


def _outages(conn, sid: str) -> tuple[TruckOutage, ...]:
    return tuple(TruckOutage(*r[:-1], r[-1].isoformat()) for r in conn.execute(
        "SELECT outage_id, truck_id, from_h, until_h, reason, reported_by, reported_at FROM truck_outages "
        "WHERE scenario_id = %s AND ended_at IS NULL ORDER BY outage_id", (sid,)))


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def _option(row) -> RecoveryOption:
    d = dict(zip(_OPTION_COLS, row, strict=True))
    d["legs"], d["capacity_legs"] = tuple(d["legs"]), tuple(d["capacity_legs"])
    return RecoveryOption(**d)


def option_from_json(d: dict) -> RecoveryOption:
    d = {**d, "legs": tuple(d["legs"]), "capacity_legs": tuple(d["capacity_legs"])}
    return RecoveryOption(**{k: d[k] for k in _OPTION_COLS})
