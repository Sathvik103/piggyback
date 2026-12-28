# <img src="docs/img/logo.svg" width="36" align="top" alt=""> Piggyback

[![CI](https://github.com/Sathvik103/piggyback/actions/workflows/ci.yml/badge.svg)](https://github.com/Sathvik103/piggyback/actions/workflows/ci.yml)

**Recovers stranded parcels onto trucks that are already running and have spare room, planned on how late trucks are really running.**

**[Try the live demo](https://piggyback-4hj1.onrender.com/app/)**: no account needed, press *Try the demo* and you get a private copy of the scenario for 2 hours. It runs on Render's free plan, so the first visit after a quiet spell takes about a minute to wake up.

When a parcel gets stuck in a line-haul network (held, mis-sorted, misrouted, or left behind by a late truck), carriers typically rebook it onto the next scheduled service, or send a dedicated truck. Piggyback:
- **detects** stranded parcels from scan histories,
- **plans on observed delays**, not the published timetable,
- **prices each option by its expected outcome**: how likely its connections are to hold, given how late trucks have been running, and how likely the flag is to be real,
- **optimizes all parcels at once** with CP-SAT, so they don't fight over the same spare space,
- and hands an operator **a queue of explainable recommendations** to accept, change or dismiss, live across every operator's screen.

## Results at a glance

Against TMS-style next-service rebooking, on a simulated India line-haul network with real road distances (OpenStreetMap via OSRM). Every number is reproducible from its seed, ± is a 95% confidence interval, and parameters were tuned only on separate validation seeds.

| Claim | Number | Evidence |
|---|---|---|
| Lower realized penalty (money spent + value of hours late), one planning round | **−31.1%** (±2.2), better in 177 of 180 scenarios | [REPORT.md](results/REPORT.md) |
| More stranded parcels on time; far fewer failed recoveries | **+6.4 pp**; failures **2.8% vs 10.6%** | [REPORT.md](results/REPORT.md) |
| Holds under six conditions it wasn't designed around | **−20% to −39%**, 19–20 of 20 wins in each | [ROBUSTNESS.md](results/ROBUSTNESS.md) |
| Over whole 24 h shifts, re-planned hourly as bookings break | **−10.7%** (±9.0), better in 13 of 20 (smaller margin, disclosed) | [SHIFT.md](results/SHIFT.md) |
| Plan quality at scale, 3,000 to 40,000 shipments | within **0.93%** of the proven optimum; greedy is 17–58% worse | [SCALING.md](results/SCALING.md) |
| Operators one instance serves (p95 ≤ 1 s, live updates within 3 s) | **93** on 1 vCPU, **137** on 2, **212** on 4 | [CAPACITY.md](results/CAPACITY.md) |
| Detection of stranded parcels, 30 seeds | precision **0.92**, recall **0.96** | [Detection](#detection) |

These are results on Piggyback's own simulator, built to be fair (baselines get a second chance at parcels that strand later), not evidence from a real network.

![Demo: working the queue with the keyboard, comparing a recovery option, accepting it, then the network map and the benchmark](docs/img/demo.gif)

<table><tr>
<td><img src="docs/img/queue.png" alt="Operator queue: urgency-sorted stranded parcels, a recovery card comparing options with arrival vs deadline, cost and truck load, and the route on a map"></td>
<td><img src="docs/img/replay.png" alt="Shift replay: a whole simulated shift worked hour by hour by Piggyback and next-service rebooking, with a time slider, recoveries in flight on the map, and both policies' results side by side"></td>
</tr><tr>
<td><img src="docs/img/network.png" alt="Network map with the plan's piggyback routes, dedicated trucks, closures and a hub's departures with free capacity"></td>
<td><img src="docs/img/benchmark.png" alt="Benchmark page: headline result with confidence interval and the stress-test dot plot"></td>
</tr></table>

**Contents:** [How it works](#how-it-works) · [Quick start](#quick-start) · [Detection](#detection) · [Recovery](#recovery) · [Benchmark](#benchmark-piggyback-vs-what-carriers-do-today) · [Whole shifts](#a-whole-shift-hour-by-hour) · [Scaling](#scaling) · [Capacity](#capacity) · [Web app](#web-app) · [API](#api) · [Reproduce every number](#reproduce-every-number) · [Limitations](#known-limitations) · [Design decisions](docs/DECISIONS.md)

## How it works

```mermaid
flowchart LR
    SIM["Simulator<br/>(or real scan feed)"] -->|timetable, shipments,<br/>scans, disruptions| DB[(Postgres + PostGIS)]
    DB --> DET["Detection<br/>scans vs booking,<br/>observed trip delays"]
    DET --> OPT["Options<br/>piggyback · truck · local<br/>on the delay-aware network"]
    OPT --> RISK["Risk pricing<br/>P(connections hold),<br/>P(flag is real)"]
    RISK --> CPSAT["CP-SAT<br/>one option per parcel,<br/>shared truck capacity"]
    CPSAT --> UI["Operator console<br/>accept · alternative · dismiss"]
    UI -->|decisions hold capacity,<br/>live to every operator| DB
    SIM -.->|ground truth,<br/>scoring only| BENCH["Benchmarks<br/>snapshot · stress · whole shifts"]
    CPSAT --> BENCH
```

| Layer | What it is |
|---|---|
| `simulator/` | Seeded India line-haul world: 25 hubs, timetable, 3,000 shipments, scan histories, strandings, disruptions, trip delays, upload lag, stress conditions, and a shift mode where the world keeps running. Ground truth kept apart. |
| `detection/` | Rule-based, explainable detector reading only what an operator can see. |
| `recovery/` | Delay- and disruption-aware planning network, recovery options, risk pricing, CP-SAT optimizer with exact pruning, greedy and do-nothing baselines, replay against the truth. |
| `benchmark/` | Head-to-head vs carrier-style policies with ablations, paired 95% CIs, sensitivity, stress tests, a rolling whole-shift engine, and scaling. |
| `db/`, `api/` | Postgres as system of record (migrations, append-only decisions, capacity holds that can't be overbooked, live events via `NOTIFY`), FastAPI with sign-in, roles, metrics and request tracing. |
| `web/` | React + TypeScript operator console (Vite, Tailwind, shadcn/ui, TanStack Query, MapLibre + deck.gl), light and dark, phone layouts, WCAG 2.1 AA checked. |

CI runs lint, 130 Python tests (including Postgres, a concurrency race, the API and demo sandboxes), a benchmark smoke run, 28 Playwright browser tests (end to end, accessibility in both themes, a phone layout, a demo guest) and a load-test smoke run on every push.

## Quick start

With Docker, the whole app in one command:

```bash
docker compose --profile app up -d --build
```

```bash
docker compose exec api python -m db user add asha --name "Asha R."
```

Then open http://localhost:8000/ and sign in (API docs at `/docs`).

**Demo mode**, for letting anyone try it without an account: start it with `PIGGYBACK_DEMO_TEMPLATE=demo docker compose --profile app up -d --build` and the sign-in page leads with **Try the demo**. Each visitor gets a private copy of the scenario for two hours and a short guided tour. [docs/DEPLOY.md](docs/DEPLOY.md) covers hosting it publicly (a Render blueprint is in [`render.yaml`](render.yaml)).

For development:

```bash
pip install -r requirements.txt
docker compose up -d db                                     # Postgres 16 + PostGIS on localhost:5433
python -m db seed demo --seed 42                            # a scenario straight into Postgres
python -m db user add asha                                  # an operator (prompts for a password); --role viewer for read-only
(cd web && npm ci && npm run build)                         # build the console into api/static
python -m uvicorn api.app:create_app --factory --port 8000  # console at http://localhost:8000/
```

Every route except `/health`, `/benchmark` and `/auth/*` needs a signed-in user. On Windows, `scripts/start_docker.ps1` starts Docker Desktop and the database; it works around a Docker Desktop bug where leftover socket files make it crash on start. The database is on port **5433**, so it doesn't clash with a local Postgres. Tests use a separate `piggyback_test` database that they wipe and re-migrate.

## What the simulator builds

One call to `generate_scenario(seed=...)` returns a complete, replayable world (seed 42 numbers shown):

- **Network**: 25 Indian hub cities and 94 directed lanes (minimum spanning tree + 3 nearest neighbours by real road distance, so always connected).
- **Timetable**: 80 corridors repeating every 12 h or 24 h: 647 trips and 1,264 legs over 144 h. Every leg has sampled spare kg and m³.
- **Shipments**: 3,000 with priority-based deadlines, each booked on its earliest-arrival itinerary. The operator sees only scans that reached the system by "now" (hour 36).
- **Noise**: 20% of trips run 0.5–4 h late, and 5% of scans upload 1–6 h late, so healthy parcels sometimes look lost.
- **Strandings**: individual `MISROUTE`, `LOST_SCAN` and `HELD` cases, burst `MISSORT` incidents at one hub, and `MISSED_CONNECTION`s caused by late trips. Seed 42 has 261 stranded shipments.
- **Disruptions**: trip breakdowns, hub closures and lane delays.
- **Shift mode** (`shift_h=24`): strandings, new shipments and disruptions keep arriving through the shift, and `OperatorView.at(sc, t)` shows only what had been recorded by hour `t`.
- **Ground truth** (`sim_truth`, `sim_trip_delays`, `Scenario.truth`) is kept apart, so detection and planning never see it. It exists only for scoring and replay.

Knobs: `capacity_tightness`, `anomaly_rate`, `n_incidents`, `n_disruptions`, `n_shipments`, `trip_delay_rate`, `scan_lag_rate`, `shift_h`, each also a CLI flag.

## Detection

`detection.detect(view)` sees only an `OperatorView`: the timetable, shipments, visible scans and disruptions, never the truth. For each undelivered shipment it compares the visible scans with the scans its booking should have produced, with expected times shifted by how late each trip is observed to be running. It flags `HELD`, `MISROUTE`, `LOST_SCAN`, `MISSED_CONNECTION`, `STALLED` and `MISSORT` (a cluster of stalls at one hub), and `AT_RISK` for parcels on a late truck that will miss their connection. Each flag carries the hub where the parcel probably is, how overdue it is, a confidence score and the evidence.

Over seeds 1–30: precision 0.918, recall 0.965, F1 0.941. Type and hub are right for over 99% of correct flags. Most false positives are scans that uploaded late; `--grace` trades recall for precision.

## Recovery

1. **Options** (`recovery.generate_options`): the parcel is assumed to be at the suspected hub, ready after a handling time that depends on what went wrong. It gets up to 3 **piggyback** itineraries on scheduled trips with enough spare kg and m³, a **dedicated** truck, **local** delivery if it is already at its destination, or **none**. The planner's timetable shifts trips by their observed delay, applies lane delays, drops legs after breakdowns, and blocks loading at closed hubs.
2. **Risk pricing** (`recovery.risk`): a plan that rides several trucks depends on trucks that haven't run yet. Piggyback learns how late trucks run from the ones the operator has already watched (never from the truth) and prices each option by its *expected* penalty: the chance every transfer holds, the expected lateness if it does, and a rebooking penalty if it doesn't. Lateness is weighted by the calibrated chance that the flag is real. Routes with and without a safety buffer are priced side by side, so a connection with an hour of slack that holds 85% of the time can beat a route that is certainly seven hours late.
3. **Optimizer** (`recovery.solve_cpsat`): one option per shipment, minimizing cost + ₹250 × priority weight (EXPRESS 3, STANDARD 2, ECONOMY 1) × expected hours late, with every leg kept within its spare capacity. Options that can never be needed (another option for the same parcel costs no more and rides a subset of its legs) are pruned exactly before the solve. The baselines are `solve_greedy` (most to lose goes first) and `solve_none`.
4. **Replay** (`recovery.replay`): runs a plan against the truth. A plan fails if the parcel isn't at the hub it starts from, or if a trip ran later than anyone had observed and a connection breaks.

## Benchmark: Piggyback vs what carriers do today

`python -m benchmark.run` runs 180 scenarios (seeds 1–20 × capacity tightness 0.3/0.6/0.9 × anomaly rate 0.02/0.04/0.08), runs every policy on each, replays every plan against the ground truth, and writes [results/REPORT.md](results/REPORT.md). All policies get the same detections, so the comparison isolates *recovery*.

**Baselines:** **next service, FCFS** (a typical TMS auto-rebook: the earliest service with room on the published timetable, in the order problems appear); **next service + truck for late EXPRESS** (plus a control-tower rule of thumb); **do nothing**. The next-service baselines still rebook a parcel when it strands later.

| Piggyback vs | Δ stranded on time | Δ realized penalty¹ | Failed recoveries | Lower penalty in |
|---|---|---|---|---|
| Next service, FCFS | **+6.4 pp** (±0.7) | **−31.1%** (±2.2) | **2.8% vs 10.6%** | 177 / 180 |
| Next service + truck for late EXPRESS | −2.5 pp (±0.8) | **−48.4%** (±1.6) | 2.8% vs 9.6% | 180 / 180 |
| Do nothing | +69.8 pp | −85% | — | 180 / 180 |

¹ Money spent + ₹250 × priority weight × hours late. Against next-service the win holds whatever a late hour is worth, from ₹50 to ₹1000 (−16.6% to −34.5%). The truck rule gets more parcels on time by spending ₹8.2 lakh per scenario on trucks, about 8.6× Piggyback's spend.

**Where the gain comes from** (each ablation changes one ingredient):

| Ingredient | Worth | Note |
|---|---|---|
| Delay-aware planning | **−25.5%** | Failed recoveries 9.3% → 2.8%. Most of the gain. |
| Risk pricing (vs a fixed 1.5 h buffer) | **−4.7%** (±1.3, 133/180) | +1.8 pp on time; failures rise 1.9% → 2.8% because some tight connections break (disclosed). −15.1% over whole shifts. |
| CP-SAT (vs greedy) | **−3.9%** | About zero when trucks have room, −8.5% when capacity is tight. |
| Stranding calibration | no measurable effect (−0.0% ± 0.2) | With 92% detection precision there are few doubtful flags to save money on. |
| Waiting until stranded (vs rebooking at-risk parcels early) | not significant (+0.6% ± 1.2) | Early rebooking was significantly better in two stress conditions, so this one is close. |

**Disclosed default changes.** Piggyback first rebooked at-risk parcels proactively; its own ablation showed that didn't pay, so the default became wait-then-act and the benchmark was re-run. Risk pricing was built as a candidate, tuned only on validation seeds 101–110, and became the default only after it beat the fixed buffer on the reported seeds and over whole shifts. The numbers above are for the shipped default.

**Robustness** (`python -m benchmark.run --stress`, [results/ROBUSTNESS.md](results/ROBUSTNESS.md)): each condition changes one thing from the default world, 10 seeds × tightness 0.6/0.9.

| Condition | Δ penalty vs next service | Δ on time | Failed: Piggyback / next service | Wins |
|---|---|---|---|---|
| Default world | **−27.3%** (±6.1) | **+5.2 pp** | 2.8% / 9.4% | 20 / 20 |
| Delays start mid-trip (early scans look on time) | **−25.4%** (±8.6) | **+4.3 pp** | 2.4% / 8.2% | 19 / 20 |
| 3% of trips silently cancelled | **−20.1%** (±4.7) | **+5.6 pp** | 8.6% / 15.5% | 20 / 20 |
| Spare room scarce on busy corridors and evenings | **−28.6%** (±5.5) | **+7.5 pp** | 3.2% / 10.9% | 20 / 20 |
| 3× noisier scan uploads | **−27.8%** (±6.0) | **+5.5 pp** | 2.8% / 9.3% | 20 / 20 |
| Twice as many late trips | **−39.3%** (±6.9) | **+8.6 pp** | 4.5% / 15.3% | 20 / 20 |

Mid-trip delays used to be the weak spot (−17.0% under the fixed buffer); risk pricing is worth −9.1% there, because the learned spread of delays already allows for trucks that look on time and then slip. Silent cancellations triple Piggyback's failures, since no planner can see them coming, but it still fails at about half the baseline's rate.

### A whole shift, hour by hour

The benchmark above is a snapshot: one look at the network, one plan. `python -m benchmark.shift` runs the network as a digital twin over a 24-hour shift ([results/SHIFT.md](results/SHIFT.md)). Every hour each policy sees only what has been scanned so far, books recoveries that hold real truck space for the rest of the shift, and finds out the hard way when a booking breaks: the parcel comes back 2 h later at the hub where it got stuck, for up to 3 tries. Bookings that break after the shift ends are still replanned, so nothing is scored as lost just because the clock stopped. 10 seeds × tightness 0.6/0.9:

| Piggyback vs | Δ on time | Δ realized penalty | Bookings that broke, per shift | Lower penalty in |
|---|---|---|---|---|
| Next service, FCFS | **+2.2 pp** (±1.4) | **−10.7%** (±9.0) | 23 vs 52 | 13 / 20 |
| Next service + truck for late EXPRESS | −6.9 pp (±1.2) | **−63.9%** (±5.2) | 23 vs 49 | 20 / 20 |
| Previous default (fixed 1.5 h buffer) | **+1.7 pp** (±0.8) | **−15.1%** (±5.7) | 23 vs 22 | 17 / 20 |

- **Next-service rebooking is a much tougher rival when it gets to try again every hour.** Its bookings break more than twice as often as Piggyback's, but each break is cheap to retry on the next truck, so the snapshot's −31% shrinks to about −11%, and Piggyback loses 7 of the 20 shifts.
- **The fixed buffer lost to next-service over whole shifts** (+7.1% penalty, ±14.0, better in only 10 of 20). Measuring why led to risk pricing: the buffer discarded connections that usually work, and hourly re-planning made those losses add up.

### Scaling

`python -m benchmark.scaling` grows the network from 3,000 to 40,000 shipments with nearly full trucks (3 seeds each, CP-SAT limit 30 s, [results/SCALING.md](results/SCALING.md)). Plan time is what an operator waits for after pressing re-plan.

| Shipments | Stranded parcels | Plan time | Proven optimal | Worst gap to optimum | Greedy's extra cost |
|---|---|---|---|---|---|
| 3,000 | 230 | 1.0 s | 3 / 3 | 0% | +17.2% |
| 6,000 | 580 | 31 s | 0 / 3 | 0.40% | +57.6% |
| 10,000 | 849 | 32 s | 0 / 3 | 0.93% | +56.5% |
| 20,000 | 1,678 | 33 s | 0 / 3 | 0.69% | +52.4% |
| 40,000 | 3,388 | 38 s | 0 / 3 | 0.75% | +48.0% |

From 6,000 up CP-SAT uses its 30 s limit, and its lower bound proves every plan is within 0.93% of the best possible. Risk pricing first broke the largest size (one seed ended 17.1% off, because pricing two route sets gave the solver 15% more options). Two changes fixed it: exact pruning of options that can never be needed, and pricing the objective in ₹10 steps (at most ₹5 off per parcel), which let CP-SAT converge. Warm-starting from the greedy plan was tried earlier and dropped (11.5% worse at 40,000); a greedy safety net means CP-SAT never returns anything worse than greedy.

## Capacity

Nothing is hosted publicly; the app ships as a Docker image. `python scripts/capacity.py` measures how many operators one instance of that image serves before it breaks its service level: p95 latency ≤ 1 s over every request, < 0.5% errors, and ≥ 99% of live updates reaching every browser within 3 s. Each operator pauses about 3 s between actions, as people do, and has a browser on the live stream. The image runs with its CPUs capped like a cloud instance, and the ramp bisects to the limit ([results/CAPACITY.md](results/CAPACITY.md)).

| Instance | Concurrent operators | Requests/s at that load | Decisions/s | p95 |
|---|---|---|---|---|
| 1 vCPU | **93** | 47 | 9.0 | 901 ms |
| 2 vCPU | **137** | 71 | 13.6 | 349 ms |
| 4 vCPU | **212** | 108 | 20.6 | 539 ms |

Below the limit no request failed and every live update reached every browser within 3 s; past it, p95 climbs over a second and the event streams fall behind. The API is stateless apart from per-process caches, and each process listens to Postgres for live updates itself, so instances can sit behind a load balancer.

**Two fixes this test led to.** The first runs plateaued near 80 requests/s whatever the CPU. Profiling found (1) "the decision in force" computed by scanning the whole append-only log on every request (37,272 decisions by then), so a long-running deployment would have slowed down forever; a trigger-kept `decision_heads` table now makes it under 1 ms; and (2) FastAPI's per-value JSON encoder costing 34 ms of CPU per queue response, now 5 ms. Measuring from inside the Docker network removed a third ceiling, Docker Desktop's port-forwarding proxy. These numbers come from one laptop shared with Postgres and the load generator, so treat them as conservative.

## Web app

`web/` is served by the API at `/app/`. For development, `npm run dev` in `web/` proxies API calls to `localhost:8000`.

- **Queue** (home): flagged parcels sorted by how soon they're due, filterable by priority and kind, split into open, watching (at risk) and decided. The recovery card shows what happened with the detector's evidence and recent scans, the plan's recommendation and live alternatives (arrival against the deadline, cost, how full the fullest truck gets), and a one-line reason. Operators **accept**, **pick an alternative**, or **dismiss** a false alarm; if another operator took the space first, the card refreshes its options. Keyboard: J/K move, A accept, D dismiss, 1–9 pick an option.
- **Network:** India with its states and neighbours, lanes drawn as curves, hubs sized by parcels needing a decision, and the latest plan's piggyback hops with traffic flowing in the direction of travel (still under reduced motion, or on devices too slow to draw it smoothly). Clicking a hub lists its next 24 h of departures with free capacity.
- **Network in 3D:** the same plan as a tabletop model you can turn, played over time. Every box is one parcel: stacked where it waits, on the bed of the truck it rides, then piled where it arrives, at the times the planner expects. Follow a parcel to chase its truck, or watch a 40-second story built from the plan's own numbers. three.js loads only when the view is opened (about 164 KB gzipped), and devices without WebGL stay on the map.
- **Plans:** run CP-SAT, greedy or do-nothing; browse saved plans and the decision log. A dashed "lab only" panel replays a plan against the ground truth.
- **Replay:** a whole simulated shift worked hour by hour by Piggyback and by next-service rebooking, side by side, on a time slider (1×, 3×, 6×). The map shows recoveries in flight, dedicated trucks, closures and lane delays; the day's result is set against all 20 days of the shift benchmark. Lab only, since the simulator's truth decides which bookings break.
- **Benchmark:** the headline with its confidence interval, the stress plot, where the gain comes from, and the method.
- **Lab:** scenarios (including the stress conditions) and detection precision and recall against the truth.
- **Demo mode:** with `PIGGYBACK_DEMO_TEMPLATE` set, visitors press **Try the demo** and get a guest session in a private copy of that scenario, with a five-step guided tour (queue, recommendation, map, replay, benchmark). Guests can do everything an operator can inside their copy and see nothing else. Copies share the template's cached world, so a visitor costs a few thousand database rows and no extra memory; they expire after two hours. Limits per address and in total keep a public instance from filling up.

When another operator decides or plans, the queue, map and plans refresh in place with a short notice. Light and dark themes; on phones the rail becomes a bottom tab bar and panels stack. The base map is built from Natural Earth's India point-of-view boundaries (171 KB, committed): no tile server or API key, works offline, and India's borders match the official map of India.

## API

FastAPI backed by Postgres, the system of record for scenarios, plans and decisions. Derived data (the operator view, the planner's networks, detections) is cached in memory per scenario. Interactive docs at `/docs`.

| Route | What it returns |
|---|---|
| `GET /scenarios`, `POST /scenarios` | List scenarios, or generate one from a seed and the benchmark knobs |
| `GET /scenarios/{id}`, `/network`, `/disruptions` | Summary, hubs and lanes as GeoJSON, known disruptions |
| `GET /scenarios/{id}/motion` | Every leg on the road in the next `window_h` hours, at the times the planner expects (drives the 3D view) |
| `GET /scenarios/{id}/detections` | Flags, filterable by `kind`, `hub` and `priority`, with `grace_h`, paging and counts |
| `GET /scenarios/{id}/shipments/{sid}` | A shipment's booking, visible scans, detection and plan choices |
| `GET /scenarios/{id}/shipments/{sid}/options` | Live, risk-priced recovery options against capacity still free |
| `GET /scenarios/{id}/hubs/{hub}` | Parcels stuck at a hub, and departures with spare room |
| `GET /scenarios/{id}/trucks[/{truck}]` | Trucks with number plates; one truck's trips, and what each outage stops: trips, and parcels left without a ride |
| `POST /scenarios/{id}/trucks/{truck}/outages`, `POST .../outages/{n}/end` | Take a truck off the road between two times, or put it back early; 409 if it is already off then |
| `POST /scenarios/{id}/plans`, `GET .../plans[/{plan_id}]` | Plan stranded parcels with `cpsat` / `greedy` / `none` (`include_at_risk` adds AT_RISK ones); saved plans and their choices |
| `POST /scenarios/{id}/decisions`, `GET .../decisions` | `ACCEPT` a plan's choice or a live option, `DISMISS`, or `REVOKE`; 409 if the capacity is gone or its truck is off the road. Decisions in force. |
| `GET /scenarios/{id}/events` | Server-sent events: `decision`, `plan` and `truck` as each commits, `resync` if any may have been missed |
| `POST /auth/login`, `/auth/logout`, `GET /auth/me` | Sign in, sign out, who is signed in |
| `GET /auth/config`, `POST /auth/guest` | Whether demo mode is on; start a guest session in a private sandbox |
| `GET /metrics` | Prometheus metrics (loopback or bearer token) |
| `GET /scenarios/{id}/evaluation/...`, `GET /lab/shift` | Lab only, reads ground truth: detection score, plan replays, a whole-shift replay |

- **No overbooking:** an accepted recovery holds spare kg and m³ on its legs (a database view over the append-only decision log, so it can't drift). Accepting locks the legs in leg-ID order, so two operators approving onto the same truck at once can't overbook it or deadlock; a test races two threads to prove it.
- **Live updates:** database triggers `NOTIFY` every committed decision and plan; each API process `LISTEN`s once and relays to browsers as server-sent events, across processes. Slow or reconnecting clients are told to re-sync.
- **Accounts:** salted scrypt passwords, HttpOnly session cookies stored only as SHA-256, operator and read-only viewer roles, throttled failed sign-ins, and foreign-`Origin` writes refused. `python -m db user add | passwd | list | disable | enable | remove`.
- **Operations:** Prometheus metrics, an `X-Request-ID` on every response and one JSON log line per request. The load test found the default 40-thread request pool starving the live-update event loop (p50 4.9 s); capping it at 4 (`PIGGYBACK_THREADS`) brought that to 0.6 s at the same throughput ([results/LOAD.md](results/LOAD.md)).
- Only `/evaluation/` and `/lab/` routes read ground truth, and a test checks that no operator route returns a truth field.

## Reproduce every number

| Command | Writes | Time (8 cores) |
|---|---|---|
| `python -m benchmark.run` | [results/REPORT.md](results/REPORT.md), `benchmark.csv` | ~10 min |
| `python -m benchmark.run --stress` | [results/ROBUSTNESS.md](results/ROBUSTNESS.md), `stress.csv` | ~10 min |
| `python -m benchmark.shift` | [results/SHIFT.md](results/SHIFT.md), `shift.csv` | ~2 min |
| `python -m benchmark.scaling` | [results/SCALING.md](results/SCALING.md), `scaling.csv` | ~10 min |
| `python scripts/capacity.py --out results/CAPACITY.md` | [results/CAPACITY.md](results/CAPACITY.md) (needs the API running) | ~10 min per instance size |
| `python scripts/loadtest.py --out results/LOAD.md` | [results/LOAD.md](results/LOAD.md) (needs the API running) | 1 min |
| `python scripts/eval_detection.py 30` | detection precision and recall over seeds 1–30 | ~1 min |
| `python scripts/calibrate_detection.py` | `recovery/data/calibration.json` (validation seeds only) | ~2 min |
| `python -m pytest` · `ruff check .` | tests (DB tests skip if Postgres is down) · lint | ~3 min |
| `cd web && npm run e2e` | Playwright end to end, accessibility and phone tests against the running API | ~3 min |
| `cd web && npm run screenshots` · `npm run demo && python ../scripts/make_demo_gif.py` | the README images and demo GIF | ~2 min |

The CLIs also work without a database: `python -m simulator.cli --seed 42 --out data/scenario_42`, then `python -m detection.cli data/scenario_42` and `python -m recovery.cli data/scenario_42`.

## Layout

```
simulator/   models, hub data, generator (snapshot and shift modes), CSV/JSON export, CLI
detection/   operator view (no truth, or as of any hour), detector, scoring, CLI
recovery/    planner's timetable, options, risk pricing, CP-SAT/greedy optimizer, replay vs truth, CLI
benchmark/   baseline + ablation policies, grid runner, report, rolling shift engine, scaling
api/         FastAPI app, scenario store, auth, live events, shift replays; serves the built console
web/         React + TypeScript console (Vite, Tailwind, shadcn/ui, TanStack Query, MapLibre + deck.gl)
db/          migrations, migration runner, repository, `python -m db` admin CLI
results/     every published number, as CSV and Markdown
scripts/     load and capacity tests, detection evaluation and calibration, base map and road data builders
tests/       simulator, migrations, Postgres (incl. a concurrency race), detection, recovery, risk, shifts, API
docs/        DECISIONS.md (every design decision, its trade-offs, what was tried and dropped), DEPLOY.md
```

## Known limitations

- Results come from Piggyback's own simulator. Road distances and drive times are real (OSRM over OpenStreetMap), but truck speed is scaled to an assumed 45 km/h average, vehicle costs and the ₹250 value of a late hour are assumed, and spare capacity is sampled rather than derived from real loads.
- The replay checks each parcel's own plan against the truth but doesn't re-simulate the network afterwards; the shift benchmark does, hour by hour, but only for bookings and their breaks.
- Not hosted yet: demo mode, `render.yaml` and [docs/DEPLOY.md](docs/DEPLOY.md) are ready for a public instance. Cross-origin requests are allowed only from localhost. Accounts are local to the database: no single sign-on, password reset by email, or per-scenario permissions. The sign-in throttle is per API process.
- Detections aren't stored: they're recomputed (and cached) from the scans, which keeps them consistent with the detector's code.
- About 4% of hub pairs can't be completed before the timetable ends at hour 144; for those, recovery can only use a dedicated truck.
- The browser tests cover each page's main path, two operators seeing each other's decisions live, sign-in, read-only viewers, WCAG 2.1 AA in both themes and a phone layout, and fail on any console error. They don't cover every edge case.

## Data credits

Country and state boundaries come from [Natural Earth](https://www.naturalearthdata.com/) (public domain), using its India point-of-view edition.

Road distances and drive times between hubs come from the [OSRM](https://project-osrm.org/) table service over [OpenStreetMap](https://www.openstreetmap.org/copyright) data, © OpenStreetMap contributors, available under the Open Database License.
