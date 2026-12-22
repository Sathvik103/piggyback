# Deploying the public demo

The app ships as one Docker image (the API serving the built console) plus Postgres 16 with PostGIS. Demo mode lets anyone try it without an account: each visitor gets a private copy of one scenario for a couple of hours.

## What demo mode does

Turn it on by naming a template scenario in `PIGGYBACK_DEMO_TEMPLATE`. On first start the API builds that scenario (seed 42) and its first CP-SAT plan if they don't exist, so a fresh database needs no manual setup.

The sign-in page then leads with **Try the demo**. That one click:
- creates a guest account and a private sandbox: a copy of the template's timetable, shipments and plans, a few thousand rows in about half a second;
- signs the visitor in;
- opens a short guided tour.

Guests can do everything an operator can, but only inside their own sandbox: accept, dismiss, revoke, re-plan, and watch live updates. Every other scenario, including other guests' sandboxes, answers 404. Guests can't create scenarios, and they have no password to sign in with.

A sandbox shares the template's cached operator view, network and detections in the API's memory. So a visitor costs database rows, not RAM or CPU. Sandboxes, their guests and sessions are deleted when they expire, swept on every guest sign-in and every five minutes.

| Variable | Default | Meaning |
|---|---|---|
| `PIGGYBACK_DEMO_TEMPLATE` | unset (demo off) | Scenario to copy for each visitor; built on first start if missing |
| `PIGGYBACK_DEMO_HOURS` | `2` | How long a sandbox and its guest session last |
| `PIGGYBACK_DEMO_MAX` | `300` | Live sandboxes at once; beyond it the demo answers "busy, try again" (503) |
| `PIGGYBACK_DEMO_PER_IP` | `10` | New sandboxes per client address per hour (429 beyond) |
| `PIGGYBACK_TRUST_PROXY` | unset | `1` behind a reverse proxy, so the client address comes from `X-Forwarded-For` |
| `PIGGYBACK_SECURE_COOKIES` | unset | `1` behind HTTPS |
| `WEB_CONCURRENCY` | `4` | API worker processes; one per vCPU |
| `PIGGYBACK_METRICS_TOKEN` | unset | Bearer token for `/metrics` (otherwise loopback only) |
| `DATABASE_URL` | local Docker | Postgres 16 with the PostGIS extension available |
| `PORT` | `8000` | Port to listen on (hosting platforms set it) |

Operator accounts still work alongside the demo, for example for yourself: `python -m db user add <name>` with `DATABASE_URL` pointing at the hosted database.

## Sizing

From [results/CAPACITY.md](../results/CAPACITY.md): one instance serves about 93 concurrent operators on 1 vCPU, 137 on 2 and 212 on 4, at p95 under 1 s with live updates within 3 s. Demo visitors pause longer than operators working a queue, so these are conservative.

Memory is small: a worker uses about 85 MB at boot and about 105 MB with the template loaded and a shift replay cached (replays are capped at 8 per worker). A 512 MB instance with one worker is enough for a demo.

## Render (blueprint in the repo)

[`render.yaml`](../render.yaml) describes the web service: built from the Dockerfile, health check on `/health`, redeployed on every push, in Singapore (the nearest Render region to India). The database lives on [Neon](https://neon.tech) instead of Render, because Render's free databases are deleted 30 days after they're created, while Neon's free plan doesn't expire. Neon supports PostGIS, has a Singapore region, and its free compute sleeps when idle and wakes in about a second on the next connection.

The web service is on Render's **free** plan: it sleeps after 15 minutes without traffic, and the first visit after that waits about a minute. For an always-on link, change its `plan:` to `starter` (prices on render.com/pricing). On the free plan's fraction of a CPU, the first start takes a few minutes to build the demo scenario. The server is up meanwhile, and **Try the demo** answers "warming up" until it's ready.

1. **Neon:** create a project in **AWS Asia Pacific (Singapore)** with Postgres 16. On its dashboard, open **Connect**, turn **Connection pooling off**, and copy the connection string (it ends in `?sslmode=require`). It has to be the direct connection: the API holds a `LISTEN` connection for live updates, which Neon's pooler doesn't support.
2. **Render:** **New → Blueprint**, pick this repository, review the plan it shows, and apply. When it asks for `DATABASE_URL`, paste the Neon string. On an existing service, set it under the service's **Environment** tab instead.
3. Wait for the deploy. The first start runs the migrations (including `CREATE EXTENSION postgis`) and builds the demo template.
4. Open the service URL and press **Try the demo**.

Each guest copies the template's rows, so `PIGGYBACK_DEMO_MAX` is 60 in the blueprint, to stay well inside Neon's free 0.5 GB of storage. The template alone is about 20 MB.

Smoke test from anywhere:

Open these in a browser (Render's bot protection may challenge `curl`):

- `https://<your-service>.onrender.com/health`
- `https://<your-service>.onrender.com/auth/config`, which should say `"demo": true`.

## Any other Docker host

Any platform that runs a container and offers Postgres 16 with PostGIS works: Fly.io, Railway, a VM with `docker compose`, and so on. Set the variables above, expose `$PORT`, and point the health check at `/health`. On a single VM:

```bash
PIGGYBACK_DEMO_TEMPLATE=demo docker compose --profile app up -d --build
```

Put HTTPS in front (Caddy, nginx or the platform's proxy) and set `PIGGYBACK_SECURE_COOKIES=1` and `PIGGYBACK_TRUST_PROXY=1`.
