# Questions for the team: connecting, database, protocol

Date: 2026-12-18. Three topics I'd like the team's advice on before steps 3 and 4. For each: my recommendation, the evidence, and the questions I need answered. Detail is in the system design (`docs/design/system-design.md`) and the Postgres hosting comparison (`docs/decisions/postgres-hosting.md`).

## 1. Connecting: how apps reach the receiver

**Recommendation.** Run the receiver as its own ECS service behind a **public** HTTPS endpoint that serves only the ingest URL. The screens stay private.

**Evidence**

- Some apps may still run on Railway during the migration. An internal ALB inside our AWS VPC can't be reached from Railway, so an internal-only receiver would leave those apps unable to report.
- The endpoint exposes very little. It accepts one URL, needs a per-app, per-environment key, gives the same 401 for every bad key, rate-limits each key and caps reports at 32 KB. Reports are designed to carry no PHI and are scrubbed by both the catcher and the receiver. One known gap remains (names inside code identifiers), recorded for the step 9 compliance review. The catcher refuses plain HTTP outside local development.
- A firewall (for example AWS WAF) can sit in front of the public endpoint if IT wants.
- The catcher needs no change either way. It only needs a reachable HTTPS address in `OMNI_ERROR_URL`.
- A separate service scales on its own, so an error storm can't slow the screens. Inside the Omni Sentry App it would share that app's capacity and deploys. The code is the same either way.

**Questions**

1. Which apps run on Railway and which on AWS? Does our Railway plan offer static outbound IPs or private networking?
2. Is a public ingest endpoint acceptable, or must it be limited to known addresses (Railway's outbound IPs and our AWS NAT addresses)?
3. Should the receiver be its own service, or live inside the Omni Sentry App?
4. *(Added 2026-12-21, from the step 4 security review.)* Which per-IP limit or WAF rule goes in front of the receiver before any public endpoint? Each well-formed but unknown key costs a database lookup, and the per-key rate limit can't apply to a key that doesn't exist, so a flood of random keys competes with real reports for connections. A short cache of keys not found would help, but it would also delay a newly created key. My recommendation is a per-IP rate limit at the load balancer or WAF, plus a proxy that buffers requests and times out slow clients. gunicorn can't do either.

## 2. Database: where Postgres lives

**The first question is why RDS was rejected.** The answer decides most of this. Aurora is created and managed through RDS, so it is probably ruled out too, unless the reason doesn't apply to it.

**Recommendation (provisional).** Postgres on a dedicated EC2 instance with encrypted storage, point-in-time backups to S3 and daily snapshots. This is option C in the comparison. Add a standby later if our recovery targets need one.

**Evidence** (from `docs/decisions/postgres-hosting.md`; costs are estimates for us-east-1)

| Option | Cost a month (10k / 100k / 1M reports a day) | Who runs it |
|---|---|---|
| A. Container on ECS with EBS | ~$30 / $35 / $120 | Us; one zone; ECS volume quirks |
| B. Container on Fargate with EFS | ~$32 / $42 / $160+ | Not advised: network filesystem under a database |
| **C. Own EC2 instance** | ~$30 / $35 / $120 | Us; standard tooling |
| D. Aurora | ~$50–90 / $105 / $330 | Mostly AWS, but it's part of RDS |
| E. Existing Omni Postgres | ~$0 extra, unknown at high volume | Its owners; shared outages and possible PHI next door |

- Self-managed options (A and C) cost about 1–2 weeks of setup (my estimate) and a few hours a month. That is significant for one developer on a 10–14 week plan.
- Whichever option we choose, the 6-year audit log is kept by daily exports to S3 with Object Lock. Database backups alone don't keep anything that long.

**Questions**

1. Why was RDS rejected: cost, policy, control, or a past incident? Does that reason also rule out Aurora?
2. Is there an existing Omni Postgres, or a pattern in cha-platform-infra, that we should reuse? Who would be on call for this database?
3. How much data could we lose, and for how long could error tracking be down, before it matters (RPO and RTO)? Is one zone with tested restores enough?

## 3. Protocol: HTTPS with keep-alive

**Recommendation.** Keep HTTPS (HTTP/1.1, TLS 1.2+) with one reused connection per process, as decided. The v1 contract and the catcher are already built on it.

**Evidence.** A benchmark sent 100,000 fake reports per protocol, with 1 and 10 senders at a time (results in `docs/decisions/protocol-benchmark/results_100k.json`, the new-connection run in `docs/decisions/protocol-benchmark/results_noreuse_10k.json`, script in `docs/decisions/protocol-benchmark/bench.py`). It ran on WSL with zero errors.

| Finding (1 sender unless stated) | Result |
|---|---|
| HTTPS, connection reused | 458 reports/s, 2.08 ms median: about 40 million reports a day from one sender |
| Cost of TLS | 0.05 ms and 74 bytes a report, against plain HTTP |
| New connection per report | 2.7x slower and 3.2x the bytes. This is why the catcher reuses one connection |
| HTTP/2 | Slower than HTTP/1.1 here (335 reports/s) |
| gRPC | Tied with HTTPS at 1 sender (498 reports/s); only pulled ahead with 10 senders (2,120 vs 675) |
| Raw TCP with TLS | About 7x faster, but means designing our own protocol: framing, auth, errors and retries |

- **Speed isn't the limit.** Our high case is 1 million reports a day, about 12 a second. One sender has over 30x headroom, and every app process has its own sender. The catcher sends from a background thread, so the app never waits on the network.
- **Limits of the benchmark.** Client and server ran on one machine, so there was no real network hop. A real network adds round trips, which makes reusing the connection matter even more. The script predates the contract, so a few field and header names differ from v1.
- **What changing would cost.** The contract defines HTTP status codes, `Retry-After`, `Content-Length` limits and the key header, and its HTTP test cases are written for them. Moving to gRPC or raw TCP would mean:
  - a v2 contract with compliance approval;
  - a new transport and new answer handling in the catcher;
  - a rewritten mock receiver and tests;
  - for gRPC, the catcher's first third-party dependency, installed into all 12 apps (it has none today).

  My estimate is 2–3 weeks of the plan, for speed we don't need.

**Questions**

1. Is anyone expecting volumes far above 1 million reports a day, which would change this?
2. Does the load balancer we'll use support HTTP/1.1 keep-alive with an idle timeout over 30 seconds? The catcher keeps idle connections for 30 seconds.
3. Any objection to treating the protocol as settled, so steps 3 and 4 can start?
