# Receiver load test (step 4)

Date: 2026-12-21, rerun after the review fixes (step 4 plan, section 9). A measurement on one laptop, not a gate (step 4 plan, D11). The real numbers come from the pilot (step 10).

## How it ran

- **Machine.** Local Postgres 18.7 and Redis 8.4.10 in Docker on WSL2. The receiver ran under gunicorn on the same machine, so there was no network hop.
- **Server.** The production settings module (`config.settings.receiver`), logged in as `tracker_receiver`, over HTTPS with a self-signed certificate. gunicorn read `tracker/gunicorn.conf.py`, and the test set 4 workers × 4 threads (`gthread`), with keep-alive for 35 s.
- **Rate limit lifted.** The per-key limit was raised so the test measures the database, not the limiter.
- **Senders.** Each sender reuses one HTTPS keep-alive connection, as the catcher does.
- **Reports.** Fake v1 reports. The steady run spread them over 12 apps and 50 error types, each with a fresh `event_id`.
- **Code.**
  - `tracker/tests/load_driver.py`: stdlib only, adapted from `docs/decisions/protocol-benchmark/bench.py`;
  - `tracker/tests/test_receiver_load.py`.
- **Output.** Raw numbers are in [`results.json`](results.json).

To rerun it:

```
docker compose up -d --wait postgres redis
cd tracker && ../.venv/bin/pytest -m load --no-cov -s
```

## Results

| Run | Sent | Stored | p50 | p95 | p99 | max | Lock waits |
|---|---|---|---|---|---|---|---|
| Steady: 120 reports a second for 30 s, 12 senders | 3,608 (119.8/s), all 202 | 3,608 | 43.7 ms | 104 ms | 148 ms | 278 ms | None seen in 290 samples |
| Storm on one issue: 16 senders flat out for 10 s, no `event_id` | 1,047 (103.5/s), all 202 | 1,047 events, 1 issue, count 1,047 | 153 ms | 304 ms | 391 ms | 548 ms | In 97 of 98 samples; up to 12 sessions waiting, longest 358 ms |

**Nothing was lost.** Every 202 was stored, and nothing else was answered. There were no client errors and no deadlocks.

**Against the code before the review fixes.**

| Run | Steady p50 / p99 | Storm rate |
|---|---|---|
| Before the review fixes (commit `1620acb`), first run | 15.6 / 61.2 ms | 120.9 a second |
| Before the review fixes (`1620acb`), rerun the same day as the numbers above | 27.2 / 137 ms | 102.0 a second |
| After the review fixes, the numbers above | 43.7 / 148 ms | 103.5 a second |
| After the review fixes, a second run | 20.2 / 127 ms | 96.5 a second |

So the slowdown is the machine on the day. The early duplicate check and the role check cost too little to see here.

## What it means

- **The planning peak is comfortable.** About 120 writes a second across apps (the high case in the hosting document) runs at a p99 of 60 to 150 ms, depending on the day. That is far inside the catcher's 10-second limit per attempt.
- **One issue is a serial point.** Every report for the same issue takes that issue's row lock until it commits, so one hot issue stores about 100 to 120 reports a second here. Commit time on WSL's disk is probably most of each step.
  - That is at least 5× the proposed per-key limit of 20 a second, so a single key can't saturate an issue.
  - Many keys of one app in one environment could, together. They would then queue on the lock, still inside the 3-second statement timeout. A timeout gets 503, and the catcher retries.
- **Keep-alive needs a threaded worker.** gunicorn's default `sync` worker closes every connection after one response. The deployment (step 10) should use `gthread` or similar. Each thread holds its own database connection, so count workers × threads in the connection budget (system design section 3).
- **Not measured.** A real network hop, the load balancer, TLS between the load balancer and the tasks, more than one receiver task, and the hosting option's own disk.
