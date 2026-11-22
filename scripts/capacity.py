"""Capacity: how many operators one deployment serves before it breaks its service level.

    python scripts/capacity.py --server "Docker image, 2 vCPU" --out results/CAPACITY.md

Ramps realistic operators (each pausing ~3 s between actions, as people do, with their
own browser holding the live event stream) in steps against a running API, using the
same clients as scripts/loadtest.py. A step passes if:

- p95 latency over every request is at most `--slo-ms` (default 1,000 ms),
- fewer than 0.5% of requests fail (409 capacity conflicts are correct answers, not failures),
- at least 99% of live updates reach every browser within 3 s.

Capacity is the largest passing step: after the first failing step the ramp bisects
to within `--resolution`. Run the API with a CPU limit to measure an instance size, and
run this script inside the same Docker network, so requests go container to container
(on Docker Desktop, traffic from the host goes through a port-forwarding proxy that
caps throughput on its own):

    DB=postgresql://piggyback:piggyback@db:5432/piggyback
    docker run -d --name pb-cap --cpus 2 --memory 4g --network piggyback_default
        -e DATABASE_URL=$DB -e WEB_CONCURRENCY=2 piggyback-api
    docker run --rm --network piggyback_default -v "$PWD:/src" -w /src
        -e PIGGYBACK_URL=http://pb-cap:8000 piggyback-api python scripts/capacity.py --db-url $DB

(each `docker run` is one command, wrapped here).
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import os
import platform
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from loadtest import _proc_main, _split, ensure_fixtures, pct  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from db import DEFAULT_URL  # noqa: E402

LIVE_DEADLINE_MS = 3000


def run_step(a: argparse.Namespace, password: str, operators: int) -> dict:
    viewers = operators if a.viewers_per_operator else 0
    procs = max(1, min(a.procs, operators // 25 + 1))
    vprocs = max(1, min(a.procs, viewers // 50 + 1)) if viewers else 0
    ctx = mp.get_context("spawn")
    with ctx.Manager() as manager:
        splits = [n for n in _split(operators, procs) if n]
        vsplits = [n for n in _split(viewers, vprocs) if n] if viewers else []
        barrier = manager.Barrier(len(splits) + len(vsplits))
        jobs = [(a.url, password, a.scenario, n, 0, barrier, a.duration, a.seed * 1000 + operators + i, a.think)
                for i, n in enumerate(splits)]
        jobs += [(a.url, password, a.scenario, 0, n, barrier, a.duration, 0, 0.0) for n in vsplits]
        with ctx.Pool(len(jobs)) as pool:
            parts = pool.map(_proc_main, jobs)

    lat = [x for p in parts for xs in p["lat"].values() for x in xs]
    total = errors = 0
    for p in parts:
        for st in p["status"].values():
            for code, n in st.items():
                total += n
                errors += n if code >= 500 or (400 <= code != 409) else 0
    window_end = min(p["start"] for p in parts) + a.duration
    sent = {i: t for p in parts for i, t in p["sent"].items() if t <= window_end}
    live = [1000 * (t - sent[i]) for p in parts for i, t in p["received"] if i in sent]
    n_viewers = sum(p["viewers"] for p in parts)
    expected = n_viewers * len(sent)
    on_time = sum(1 for x in live if x <= LIVE_DEADLINE_MS)
    client_cpu = max(p["cpu"] for p in parts)
    r = {
        "operators": operators, "viewers": n_viewers, "rps": total / a.duration,
        "decisions_s": sum(p["decisions"] for p in parts) / a.duration,
        "p50": 1000 * pct(lat, 50), "p95": 1000 * pct(lat, 95), "p99": 1000 * pct(lat, 99),
        "error_pct": 100 * errors / max(total, 1),
        "live_ok_pct": 100 * on_time / expected if expected else 100.0,
        "live_p95": pct(live, 95), "client_cpu": client_cpu,
    }
    r["passed"] = r["p95"] <= a.slo_ms and r["error_pct"] < 0.5 and r["live_ok_pct"] >= 99.0
    return r


def report(steps: list[dict], a: argparse.Namespace) -> str:
    ok = [s for s in steps if s["passed"]]
    best = max(ok, key=lambda s: s["operators"]) if ok else None  # bisection: every larger step failed
    peak = max(steps, key=lambda s: s["rps"])
    first_fail = min((s for s in steps if not s["passed"] and (not best or s["operators"] > best["operators"])),
                     key=lambda s: s["operators"], default=None)
    why = []
    if first_fail:
        if first_fail["p95"] > a.slo_ms:
            why.append(f"p95 {first_fail['p95']:,.0f} ms")
        if first_fail["error_pct"] >= 0.5:
            why.append(f"{first_fail['error_pct']:.1f}% errors")
        if first_fail["live_ok_pct"] < 99.0:
            why.append(f"{first_fail['live_ok_pct']:.1f}% of live updates within 3 s")
    lines = [
        f"### {a.server}",
        "",
        f"Operators pausing ~{a.think:g} s between actions, "
        f"{'each with a browser on the live stream' if a.viewers_per_operator else 'no live viewers'}; "
        f"{a.duration:.0f} s per step. Service level: p95 ≤ {a.slo_ms:,.0f} ms over every request, "
        f"< 0.5% errors, ≥ 99% of live updates within 3 s. Load generated on the same machine "
        f"({os.cpu_count()} logical CPUs, {platform.system()} {platform.release()}), {date.today().isoformat()}.",
        "",
        (f"**Capacity: {best['operators']} concurrent operators** ({best['rps']:.0f} requests/s, "
         f"{best['decisions_s']:.1f} decisions/s, p95 {best['p95']:,.0f} ms)."
         if best else "**No step met the service level.**")
        + (f" The smallest failing step, {first_fail['operators']}, failed on " + " and ".join(why) + "."
           if first_fail else " Every step passed; the ramp stopped at its last step.")
        + f" Peak throughput in any step: {peak['rps']:.0f} requests/s.",
        "",
        "| Operators | Requests/s | Decisions/s | p50 (ms) | p95 (ms) | p99 (ms) | Errors | Live ≤ 3 s | "
        "Live p95 (ms) | Busiest client | Met SLO |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in steps:
        lines.append(
            f"| {s['operators']} | {s['rps']:.0f} | {s['decisions_s']:.1f} | {s['p50']:,.0f} | {s['p95']:,.0f} "
            f"| {s['p99']:,.0f} | {s['error_pct']:.2f}% | {s['live_ok_pct']:.1f}% | {s['live_p95']:,.0f} "
            f"| {100 * s['client_cpu']:.0f}% | {'yes' if s['passed'] else '**no**'} |")
    return "\n".join(lines + [""])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--url", default=os.environ.get("PIGGYBACK_URL", "http://localhost:8000"))
    ap.add_argument("--db-url", default=DEFAULT_URL)
    ap.add_argument("--scenario", default="loadtest")
    ap.add_argument("--n-shipments", type=int, default=3000)
    ap.add_argument("--steps", type=int, nargs="+", default=[25, 50, 100, 200, 300, 400, 600, 800])
    ap.add_argument("--think", type=float, default=3.0)
    ap.add_argument("--duration", type=float, default=45)
    ap.add_argument("--slo-ms", type=float, default=1000)
    ap.add_argument("--resolution", type=float, default=0.1, help="bisect until within this fraction")
    ap.add_argument("--no-viewers", dest="viewers_per_operator", action="store_false")
    ap.add_argument("--procs", type=int, default=8, help="most client processes per kind")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--server", default="API", help="how the API was run, for the report")
    ap.add_argument("--out", type=Path, help="append the report section to this file")
    a = ap.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    password = ensure_fixtures(a.db_url, a.scenario, a.n_shipments)
    steps: list[dict] = []

    def step(n: int) -> dict:
        s = run_step(a, password, n)
        steps.append(s)
        print(f"{n:>5} operators: {s['rps']:6.0f} req/s  p95 {s['p95']:7,.0f} ms  errors {s['error_pct']:.2f}%  "
              f"live<=3s {s['live_ok_pct']:5.1f}%  client cpu {100 * s['client_cpu']:.0f}%  "
              f"{'ok' if s['passed'] else 'FAIL'}", flush=True)
        time.sleep(10)  # let the server drain between steps
        return s

    lo, hi = 0, None
    for n in a.steps:
        if step(n)["passed"]:
            lo = n
        else:
            hi = n
            break
    # Narrow down between the last pass and the first failure, to within `--resolution`.
    while hi is not None and hi - lo > max(a.resolution * lo, 5):
        mid = (lo + hi) // 2
        if step(mid)["passed"]:
            lo = mid
        else:
            hi = mid
    steps.sort(key=lambda s: s["operators"])
    text = report(steps, a)
    print(text)
    if a.out:
        with open(a.out, "a", encoding="utf-8") as f:
            f.write(text + "\n")
        print(f"appended to {a.out}")


if __name__ == "__main__":
    main()
