# Piggyback capacity

How many operators one instance of the production Docker image serves before it breaks its service level. Measured by `python scripts/capacity.py` against the image with its CPUs capped like a cloud instance (`docker run --cpus N --memory 4g`, one API worker per vCPU, Postgres in its own container), with the load generator running in another container on the same Docker network.

Each step runs realistic operators for 60 s. Every operator pauses about 3 s between actions (list the queue, open a parcel and its live options, accept or dismiss, then revoke so the scenario stays steady) and has a browser holding the live event stream open. After the first failing step the script bisects to within 10%. A step passes only if:
- p95 latency over every request is at most 1 s,
- under 0.5% of requests fail (409 capacity conflicts are correct answers, not failures),
- at least 99% of live updates reach every browser within 3 s.

## Summary

| Instance | Concurrent operators | Requests/s at that load | Decisions/s | p95 | Peak requests/s in any step |
|---|---|---|---|---|---|
| 1 vCPU | **93** | 47 | 9.0 | 901 ms | 48 |
| 2 vCPU | **137** | 71 | 13.6 | 349 ms | 72 |
| 4 vCPU | **212** | 108 | 20.6 | 539 ms | 141 |

- **Capacity grows with CPUs:** 1 → 2 vCPU gives 1.5× the operators, 1 → 4 vCPU 2.3×. Request handling is CPU-bound Python, so each worker process adds throughput, less than linearly because Postgres, the live-update relay and the load generator share one host.
- **What breaks first is latency, then live updates.** Below the limit every live update reached every browser within 3 s and no request failed. Past it, p95 climbs over a second and the event streams fall behind (at 2 vCPU and 200 operators only 65% of updates arrived within 3 s).
- **For scale beyond one instance**, the API is stateless apart from per-process caches, and each process listens to Postgres for live updates on its own, so instances can sit behind a load balancer; the next limit would be Postgres itself.

All runs share one laptop (16 logical CPUs, Windows 11, Docker Desktop on WSL 2) on 2026-11-22. A Linux VM of the same size, with Postgres on its own host, should do at least as well; treat these as conservative per-instance numbers, not a guarantee.

## Two fixes the capacity test led to

1. **A bottleneck that grew with history.** "The decision in force" was a view running `DISTINCT ON` over the whole append-only decision log, and the test scenario had accumulated 37,272 decisions from earlier load tests, so every queue, options and capacity read got slower forever. Migration 006 keeps the latest decision per shipment in `decision_heads`, maintained by a trigger, and the view reads through it: under 1 ms instead of tens of milliseconds.
2. **JSON encoding.** FastAPI walks every returned value through `jsonable_encoder` before serializing it. For the queue (about 230 detections, 120 KB) that cost 34 ms of CPU per request, against 5 ms for `json.dumps`. Routes now return plain results straight through `json.dumps` (`api/fastjson.py`).

**How it's measured matters too.** Driving the API from the Windows host, every request goes through Docker Desktop's port-forwarding proxy, which capped throughput near 80–90 requests/s whatever the API's CPU, so 4 vCPU even measured below 2 vCPU. Running the load generator inside the Docker network removed that ceiling.

## Runs

### 1 vCPU (`--cpus 1 --memory 4g`, 1 worker)

Operators pausing ~3 s between actions, each with a browser on the live stream; 60 s per step. Service level: p95 ≤ 1,000 ms over every request, < 0.5% errors, ≥ 99% of live updates within 3 s. Load generated on the same machine (16 logical CPUs, Linux 6.6.87.2-microsoft-standard-WSL2), 2026-11-22.

**Capacity: 93 concurrent operators** (47 requests/s, 9.0 decisions/s, p95 901 ms). The smallest failing step, 100, failed on p95 1,039 ms. Peak throughput in any step: 48 requests/s.

| Operators | Requests/s | Decisions/s | p50 (ms) | p95 (ms) | p99 (ms) | Errors | Live ≤ 3 s | Live p95 (ms) | Busiest client | Met SLO |
|---|---|---|---|---|---|---|---|---|---|---|
| 50 | 28 | 5.3 | 53 | 163 | 555 | 0.00% | 100.0% | 116 | 5% | yes |
| 75 | 40 | 7.6 | 57 | 332 | 833 | 0.00% | 100.0% | 316 | 10% | yes |
| 87 | 44 | 8.5 | 82 | 742 | 1,031 | 0.00% | 100.0% | 774 | 14% | yes |
| 93 | 47 | 9.0 | 110 | 901 | 1,188 | 0.00% | 100.0% | 716 | 16% | yes |
| 100 | 48 | 9.3 | 145 | 1,039 | 1,848 | 0.00% | 100.0% | 824 | 14% | **no** |

### 2 vCPU (`--cpus 2 --memory 4g`, 2 workers)

Operators pausing ~3 s between actions, each with a browser on the live stream; 60 s per step. Service level: p95 ≤ 1,000 ms over every request, < 0.5% errors, ≥ 99% of live updates within 3 s. Load generated on the same machine (16 logical CPUs, Linux 6.6.87.2-microsoft-standard-WSL2), 2026-11-22.

**Capacity: 137 concurrent operators** (71 requests/s, 13.6 decisions/s, p95 349 ms). The smallest failing step, 150, failed on p95 1,185 ms. Peak throughput in any step: 72 requests/s.

| Operators | Requests/s | Decisions/s | p50 (ms) | p95 (ms) | p99 (ms) | Errors | Live ≤ 3 s | Live p95 (ms) | Busiest client | Met SLO |
|---|---|---|---|---|---|---|---|---|---|---|
| 100 | 53 | 10.2 | 66 | 180 | 984 | 0.00% | 100.0% | 130 | 17% | yes |
| 125 | 65 | 12.4 | 73 | 233 | 1,186 | 0.00% | 100.0% | 205 | 23% | yes |
| 137 | 71 | 13.6 | 79 | 349 | 1,506 | 0.00% | 100.0% | 421 | 26% | yes |
| 150 | 72 | 13.6 | 135 | 1,185 | 1,529 | 0.00% | 99.5% | 2,424 | 26% | **no** |
| 200 | 67 | 12.5 | 735 | 4,019 | 5,123 | 0.00% | 64.8% | 6,043 | 27% | **no** |

### 4 vCPU (`--cpus 4 --memory 4g`, 4 workers)

Operators pausing ~3 s between actions, each with a browser on the live stream; 60 s per step. Service level: p95 ≤ 1,000 ms over every request, < 0.5% errors, ≥ 99% of live updates within 3 s. Load generated on the same machine (16 logical CPUs, Linux 6.6.87.2-microsoft-standard-WSL2), 2026-11-22.

**Capacity: 212 concurrent operators** (108 requests/s, 20.6 decisions/s, p95 539 ms). The smallest failing step, 225, failed on p95 1,169 ms and 81.9% of live updates within 3 s. Peak throughput in any step: 141 requests/s.

| Operators | Requests/s | Decisions/s | p50 (ms) | p95 (ms) | p99 (ms) | Errors | Live ≤ 3 s | Live p95 (ms) | Busiest client | Met SLO |
|---|---|---|---|---|---|---|---|---|---|---|
| 200 | 102 | 19.4 | 93 | 577 | 1,341 | 0.00% | 100.0% | 558 | 31% | yes |
| 212 | 108 | 20.6 | 89 | 539 | 1,176 | 0.00% | 100.0% | 1,221 | 33% | yes |
| 225 | 106 | 20.2 | 80 | 1,169 | 1,353 | 0.00% | 81.9% | 3,611 | 33% | **no** |
| 250 | 119 | 22.5 | 72 | 1,302 | 1,728 | 0.00% | 58.1% | 5,962 | 32% | **no** |
| 300 | 117 | 22.5 | 215 | 2,936 | 3,289 | 0.00% | 61.0% | 7,443 | 32% | **no** |
| 400 | 141 | 26.8 | 128 | 5,374 | 6,745 | 0.11% | 29.4% | 7,675 | 33% | **no** |

## Before the fixes (driven from the Windows host)

The first runs: the decision log scanned on every request, the default JSON encoder, and the load generator on the Windows host, going through Docker Desktop's port-forwarding proxy. Throughput topped out near 80–90 requests/s whatever the CPU, and 4 vCPU measured *fewer* operators than 2, which is what led to the profiling and both fixes above. Because the measurement path changed as well, these numbers aren't a like-for-like baseline for the runs above; they are kept to show what was found.

#### 1 vCPU (`--cpus 1`, 1 worker)

Operators pausing ~3 s between actions, each with a browser on the live stream; 45 s per step. Service level: p95 ≤ 1,000 ms over every request, < 0.5% errors, ≥ 99% of live updates within 3 s. Load generated on the same machine (16 logical CPUs, Windows 11), 2026-11-22.

**Capacity: 81 concurrent operators** (41 requests/s, 7.7 decisions/s, p95 621 ms). The smallest failing step, 87, failed on p95 1,317 ms. Peak throughput in any step: 44 requests/s.

| Operators | Requests/s | Decisions/s | p50 (ms) | p95 (ms) | p99 (ms) | Errors | Live ≤ 3 s | Live p95 (ms) | Busiest client | Met SLO |
|---|---|---|---|---|---|---|---|---|---|---|
| 25 | 13 | 2.5 | 63 | 205 | 617 | 0.00% | 100.0% | 163 | 11% | yes |
| 50 | 27 | 5.2 | 71 | 362 | 821 | 0.00% | 100.0% | 283 | 17% | yes |
| 75 | 38 | 7.1 | 92 | 635 | 1,189 | 0.00% | 100.0% | 546 | 18% | yes |
| 81 | 41 | 7.7 | 110 | 621 | 1,790 | 0.00% | 100.0% | 412 | 16% | yes |
| 87 | 41 | 7.7 | 165 | 1,317 | 1,808 | 0.00% | 100.0% | 1,235 | 19% | **no** |
| 100 | 44 | 8.5 | 204 | 1,601 | 1,914 | 0.00% | 100.0% | 1,689 | 17% | **no** |

#### 2 vCPU (`--cpus 2`, 2 workers)

Operators pausing ~3 s between actions, each with a browser on the live stream; 45 s per step. Service level: p95 ≤ 1,000 ms over every request, < 0.5% errors, ≥ 99% of live updates within 3 s. Load generated on the same machine (16 logical CPUs, Windows 11), 2026-11-22.

**Capacity: 150 concurrent operators** (74 requests/s, 13.8 decisions/s, p95 802 ms). The smallest failing step, 162, failed on p95 1,240 ms. Peak throughput in any step: 79 requests/s.

| Operators | Requests/s | Decisions/s | p50 (ms) | p95 (ms) | p99 (ms) | Errors | Live ≤ 3 s | Live p95 (ms) | Busiest client | Met SLO |
|---|---|---|---|---|---|---|---|---|---|---|
| 50 | 28 | 5.2 | 70 | 229 | 498 | 0.00% | 100.0% | 199 | 18% | yes |
| 100 | 53 | 9.8 | 78 | 338 | 1,747 | 0.00% | 100.0% | 297 | 18% | yes |
| 150 | 74 | 13.8 | 128 | 802 | 1,920 | 0.00% | 100.0% | 714 | 21% | yes |
| 162 | 76 | 14.3 | 186 | 1,240 | 1,853 | 0.00% | 100.0% | 1,297 | 26% | **no** |
| 175 | 68 | 12.4 | 647 | 2,093 | 2,410 | 0.00% | 100.0% | 2,153 | 26% | **no** |
| 200 | 79 | 15.0 | 311 | 2,395 | 2,869 | 0.00% | 99.2% | 2,791 | 23% | **no** |

#### 4 vCPU (`--cpus 4`, 4 workers)

Operators pausing ~3 s between actions, each with a browser on the live stream; 45 s per step. Service level: p95 ≤ 1,000 ms over every request, < 0.5% errors, ≥ 99% of live updates within 3 s. Load generated on the same machine (16 logical CPUs, Windows 11), 2026-11-22.

**Capacity: 125 concurrent operators** (64 requests/s, 11.9 decisions/s, p95 457 ms). The smallest failing step, 137, failed on p95 1,267 ms. Peak throughput in any step: 84 requests/s.

| Operators | Requests/s | Decisions/s | p50 (ms) | p95 (ms) | p99 (ms) | Errors | Live ≤ 3 s | Live p95 (ms) | Busiest client | Met SLO |
|---|---|---|---|---|---|---|---|---|---|---|
| 100 | 53 | 10.0 | 66 | 256 | 1,342 | 0.00% | 100.0% | 208 | 19% | yes |
| 125 | 64 | 11.9 | 101 | 457 | 1,377 | 0.00% | 100.0% | 419 | 24% | yes |
| 137 | 63 | 12.2 | 225 | 1,267 | 2,215 | 0.00% | 100.0% | 1,256 | 26% | **no** |
| 150 | 73 | 13.8 | 144 | 1,080 | 1,916 | 0.00% | 100.0% | 1,048 | 24% | **no** |
| 200 | 84 | 15.4 | 221 | 1,812 | 2,574 | 0.00% | 100.0% | 2,010 | 25% | **no** |

