"""Demo mode: anyone can try the console as a guest, in a private sandbox.

Off unless `PIGGYBACK_DEMO_TEMPLATE` names a scenario. Then `POST /auth/guest` gives the
visitor a guest account and a private copy of that scenario (`api/store.py` shares the
template's cached world, so a sandbox costs a few thousand database rows and no extra
memory). Guests have an operator's powers inside their sandbox and see nothing else:
no other scenario, no scenario creation. Sandboxes, their guests and sessions expire
after `PIGGYBACK_DEMO_HOURS` and are swept on every guest sign-in and every few minutes.

Limits, so a public instance can't be filled up: at most `PIGGYBACK_DEMO_MAX` live
sandboxes, and `PIGGYBACK_DEMO_PER_IP` new ones per client address per hour. Behind a
reverse proxy, set `PIGGYBACK_TRUST_PROXY=1` so the client address comes from
`X-Forwarded-For` (otherwise every visitor looks like the proxy).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from fastapi import APIRouter, HTTPException, Request, Response

from .auth import COOKIE, Throttle


@dataclass(frozen=True)
class DemoSettings:
    template: str | None
    hours: float = 2.0
    max_live: int = 300
    per_ip_per_hour: int = 10
    trust_proxy: bool = False

    @property
    def enabled(self) -> bool:
        return bool(self.template)

    @classmethod
    def from_env(cls) -> DemoSettings:
        e = os.environ
        return cls(template=e.get("PIGGYBACK_DEMO_TEMPLATE") or None,
                   hours=float(e.get("PIGGYBACK_DEMO_HOURS", 2)),
                   max_live=int(e.get("PIGGYBACK_DEMO_MAX", 300)),
                   per_ip_per_hour=int(e.get("PIGGYBACK_DEMO_PER_IP", 10)),
                   trust_proxy=e.get("PIGGYBACK_TRUST_PROXY") == "1")


def client_ip(request: Request, trust_proxy: bool) -> str:
    if trust_proxy:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()  # the address the first proxy saw
    return request.client.host if request.client else "?"


def ensure_template(store, settings: DemoSettings, seed: int = 42) -> bool:
    """Create the demo template (and its first plan) if it doesn't exist yet, so a fresh
    database needs no manual setup. Several workers may start at once: an advisory lock
    lets one of them build it. True if this call created it."""
    repo = store.repo
    with repo.pool.connection() as conn:
        conn.execute("SELECT pg_advisory_lock(hashtext('piggyback:demo-template'))")
        try:
            if repo.exists(settings.template):
                return False
            store.create(settings.template, seed)
            store.create_plan(settings.template, "cpsat", 2.0, 20.0)
            return True
        finally:
            conn.execute("SELECT pg_advisory_unlock(hashtext('piggyback:demo-template'))")


def router(repo_of, settings: DemoSettings, secure_cookies: bool) -> APIRouter:
    r = APIRouter(prefix="/auth", tags=["auth"])
    created = Throttle(limit=settings.per_ip_per_hour, window_s=3600)

    @r.get("/config")
    def config():
        """What the sign-in page offers."""
        return {"demo": settings.enabled, "demo_hours": settings.hours if settings.enabled else None}

    @r.post("/guest", status_code=201)
    def guest(request: Request, response: Response):
        """Sign in as a guest with a private sandbox (demo mode only)."""
        if not settings.enabled:
            raise HTTPException(404, "demo mode is off")
        ip = client_ip(request, settings.trust_proxy)
        wait = created.retry_after(ip)
        if wait:
            raise HTTPException(429, "too many demo sessions from this address; try again later",
                                headers={"Retry-After": str(wait)})
        repo = repo_of()
        if not repo.exists(settings.template) or not repo.plans(settings.template):
            raise HTTPException(503, "the demo is warming up; try again in a minute", headers={"Retry-After": "30"})
        repo.expire_sandboxes()
        if repo.active_sandboxes() >= settings.max_live:
            raise HTTPException(503, "the demo is full right now; try again in a few minutes",
                                headers={"Retry-After": "300"})
        try:
            sid, token = repo.create_sandbox(settings.template, settings.hours)
        except LookupError as e:
            raise HTTPException(503, "the demo is warming up; try again in a minute") from e
        created.fail(ip)  # counts towards this address's hourly allowance
        response.set_cookie(COOKIE, token, max_age=int(settings.hours * 3600), httponly=True, samesite="lax",
                            secure=secure_cookies or request.url.scheme == "https", path="/")
        return repo.session_user(token)

    return r
