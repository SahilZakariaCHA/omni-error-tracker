# Decision: where Postgres lives

Status: proposed, awaiting team answers
Date: 2026-12-18
Scope: step 0 open question. Postgres as the database and HTTPS keep-alive as the protocol are already decided. This document does not reopen them.

## 1. The decision and its constraints

We need to choose where the error tracker's Postgres runs on AWS (us-east-1). The team does not want RDS. No option here is final. The team should choose after answering the questions in section 7.

Constraints from the repo:

- **Stack.** Django receiver and screens, Celery + Redis, Postgres, ECS + Terraform. Terraform lives in cha-platform-infra, which this document's author can't see. Anything about existing Omni databases is therefore a question, not a fact.
- **Tables (step 3).** apps, issues, events, issue_hourly_counts, alert_rules, alert_log, audit_log.
- **Constraints the database must enforce.** Events are unique on (app, environment, event_id), because concurrent retries can arrive. Issues are unique on (app, environment, fingerprint). The receiver runs one transaction per report: find or create the issue, save the event, increment the count. Cleanup never reduces the per-app scrubbed_count.
- **Audit log.** Every view and change in the screens is logged. It is kept for 6 years (HIPAA documentation rule) and cleanup jobs never delete it. The error report retention period is still open with compliance.
- **Sensitivity.** By design, reports carry no PHI. But names in code are a known gap, so we treat the database as sensitive and in scope for HIPAA safeguards.
- **Availability.** The receiver answers 503 when the database is down. The catcher retries 5xx answers 3 times (about 1 s, then 4 s), so it rides out roughly 5 seconds. After that, the report is dropped, and each process queues at most 100 reports. Availability matters, but error tracking isn't patient-facing.
- **Size.** The largest valid report is 20,139 bytes. A typical report is a few KB.
- **Later steps.** Step 5 runs everything in Docker Compose on WSL. Step 9 is the security and HIPAA review (TLS everywhere, limited network access, encryption at rest, backups, retention). Step 10 deploys to ECS via Terraform.
- **Team.** One developer, 10 to 14 weeks. Operational burden counts as much as the AWS bill.

### Volume assumptions used for costing (all assumptions)

| | Low | Mid | High |
|---|---|---|---|
| Reports a day | 10,000 | 100,000 | 1,000,000 |
| Average write rate | ~0.1/s | ~1.2/s | ~12/s (storm peaks maybe 10x) |
| Event row, including indexes | ~3 KB | ~3 KB | ~3 KB |
| Event retention | 90 days | 90 days | 90 days |
| Events held | 0.9 M | 9 M | 90 M |
| Event data | ~3 GB | ~27 GB | ~270 GB |
| Provisioned disk (2x headroom for bloat, WAL and growth) | 20 GB | 60 GB | 500 GB |

Other tables (issues, hourly counts, alerts) are small next to events.

**Audit log over 6 years.** Assume about 5,000 entries a day, about 500 bytes each with indexes. That is roughly 1 GB a year, or about 6 GB over 6 years. The audit log is small at every report volume, because its size depends on screen use, not on error volume.

## 2. Options

### A. Postgres container on ECS (EC2 launch type) with EBS

A Postgres container runs as an ECS service on an EC2 container instance, with its data on an encrypted gp3 EBS volume. An EBS volume lives in one Availability Zone (AZ), so the task is pinned to that AZ, and in practice to one host. There are two patterns:

- **A dedicated container instance**, with a persistent EBS volume mounted on the host and a placement constraint. This is the practical pattern.
- **ECS-managed EBS volumes attached at task launch.** For services, these are created per task (optionally from a snapshot) and are often deleted when the task stops. That lifecycle fits a persistent database poorly. Verify before relying on it.

The option is single-AZ unless we build replication.

**HIPAA fit**

- At rest: EBS encryption with a customer managed KMS key. Snapshots inherit it.
- In transit: Postgres TLS must be turned on, and we manage the certificates. Django should connect with full certificate verification. Where certificates come from is an open question.
- Backups: AWS Backup or Data Lifecycle Manager snapshots of the volume. These are crash-consistent, which Postgres recovers from if data and WAL sit on one volume. Point-in-time recovery (PITR) needs WAL archiving to S3 (pgBackRest or WAL-G are candidates).
- Access control:
  - A security group allowing the Postgres port only from the receiver, worker and screens security groups.
  - Separate Postgres roles for the app, migrations, read-only use and cleanup. The app and cleanup roles get no update or delete rights on the audit log.
  - Secrets in Secrets Manager or SSM Parameter Store.
  - Host access through SSM Session Manager, with no SSH.
- 6-year audit retention: not met by snapshots alone. See section 5.

**Operations**

- Backup and restore: we build and test them. If the host or AZ is lost, we restore from snapshot or S3 into another AZ. That takes tens of minutes to hours.
- Upgrades: minor upgrades mean changing the image tag and restarting. An outage longer than the 5-second retry window loses some reports. Major upgrades need pg_upgrade or a dump and restore, planned and rehearsed.
- Failover: none by default. ECS restarts a crashed container on the same host. Losing the host needs manual recovery.
- Who maintains it: us, including patching the ECS-optimized AMI on the host. Rough estimate: 1 to 2 weeks to set up properly, then 2 to 4 hours a month, plus a few days per major upgrade.

**Cost per month (estimate, single instance)**

| | Low | Mid | High |
|---|---|---|---|
| Instance | t4g.medium ~$25 | t4g.medium ~$25 | m7g.large ~$60 |
| gp3 | ~$2 | ~$5 | ~$40 |
| Backups (snapshots or S3) | ~$1 | ~$3 | ~$20 |
| KMS | ~$1 | ~$1 | ~$1 |
| **Total** | **~$30** | **~$35** | **~$120** |
| With a streaming standby in a second AZ | ~$55 | ~$65 | ~$220 |

**Step 3 changes:** none to the schema. We can pick any community major version. Extensions are whatever we install in the image, but core features are enough.

### B. Postgres container on ECS Fargate with EFS

**Warning: generally advised against for a database.**

- EFS is a network filesystem (NFS). Postgres depends on fast, reliable fsync and on file-locking behaviour.
- Over NFS, commit latency is higher and more variable, and throughput depends on EFS throughput modes. The receiver commits a transaction per report, so that latency is on its hot path.
- Two Fargate tasks mounting the same directory can corrupt data if anything ever starts a second Postgres, for example during a deployment overlap.

We list B for completeness. It isn't a viable choice unless a load test on EFS proves acceptable latency, and even then the corruption risk remains.

**HIPAA fit:** EFS encryption at rest with KMS. TLS on the EFS mount, plus Postgres TLS as in A. AWS Backup for EFS. Security groups on the mount targets. Same role design as A. The 6-year audit log needs section 5.

**Operations:**

- No host to patch (Fargate), which is its only real gain.
- Restarts are fast and EFS is multi-AZ, so a task can come back in another AZ. That is better than A for losing an AZ, but the risks above still apply.
- Upgrades are the same as A. Performance is hard to debug. We maintain it.

**Cost per month (estimate):** a Fargate task at 1 vCPU and 2 GB is about $29, and at 2 vCPU and 8 GB about $68. EFS Standard is ~$0.30/GB on used space. Elastic throughput and backup charges are extra and not costed here.

| Low | Mid | High |
|---|---|---|
| ~$32 | ~$42 | ~$160+ |

**Step 3 changes:** none to the schema. A load test of the receiver transaction would be needed before step 4 sign-off.

### C. Postgres on a dedicated EC2 instance (self-managed)

Postgres is installed on its own EC2 instance with encrypted gp3 EBS, outside ECS. An optional streaming-replica standby can run in a second AZ. For PITR to S3, pgBackRest or WAL-G are candidates (named only, not configured here). For high availability, manual promotion is realistic for one developer. Tools like Patroni add a consensus store and are probably too much at this size.

**HIPAA fit:** same as A: EBS and S3 encryption with KMS, Postgres TLS with certificates we manage, a tight security group, separate roles, and SSM Session Manager instead of SSH. The pgAudit extension can log database-level access to CloudWatch Logs if step 9 wants it. The 6-year audit log needs section 5.

**Operations**

- Backup and restore: pgBackRest or WAL-G give PITR to S3. AWS Backup snapshots act as a second layer. Restore drills are needed, at least quarterly.
- Upgrades: OS patches through SSM Patch Manager. Minor Postgres upgrades come from packages, with a short restart. Major upgrades use pg_upgrade, or a new standby on the new version followed by a switchover.
- Failover: none unless we add a standby. With one, manual promotion takes minutes.
- Who maintains it: us. The burden is about the same as A, and a little simpler, because no ECS placement or volume lifecycle rules get in the way. It does sit outside the ECS deploy and logging patterns the rest of the app uses.

**Cost per month (estimate):** the same as A. About $30 / $35 / $120 for a single instance, about $55 / $65 / $220 with a standby.

**Step 3 changes:** none. Full freedom on version and extensions.

### D. Aurora PostgreSQL

Aurora is created and managed through the RDS service, with the same API and console, and AWS lists it alongside RDS among its HIPAA-eligible services. It therefore very likely falls under "not RDS". It only fits if RDS was rejected for a reason Aurora doesn't share, for example the cost of a specific instance size or an old incident with a specific setup.

Its strengths, fairly stated:

**HIPAA fit:** the strongest of the options.

- KMS encryption at rest, covering storage, snapshots and replicas.
- TLS enforceable by a parameter, with AWS-managed certificates.
- IAM database authentication.
- Database activity logging via pgAudit to CloudWatch.
- Security groups.

The 6-year audit log still needs section 5, because automated backups keep at most 35 days.

**Operations**

- Backup and restore: continuous backups with PITR inside the retention window (1 to 35 days), with no setup.
- Upgrades: minor upgrades are automatic or scheduled. Major upgrades are in-place or blue/green, still planned work.
- Failover: managed. With a reader in a second AZ, failover usually takes tens of seconds. That is longer than the catcher's ~5 s retry window, so a few reports may be lost per failover.
- Who maintains it: AWS for the engine and storage. We set parameters and plan upgrades. This is the least work by far.

**Cost per month (estimate, Serverless v2 Standard)**

- Compute: the minimum of 0.5 ACU is about $44 a month.
- I/O: assumes about 20 I/Os per report at $0.20 per million.
- Scale-to-zero: don't use it for the receiver. Resuming takes longer than the retry window, so reports would be lost after quiet periods.

| | Low | Mid | High |
|---|---|---|---|
| Compute (average ACU) | ~$45–90 (0.5–1) | ~$90 (1) | ~$175 (2) |
| Storage | <$1 | ~$3 | ~$30 |
| I/O | ~$1 | ~$12 | ~$120 (I/O-Optimized may be cheaper) |
| **Total, writer only** | **~$50–90** | **~$105** | **~$330** |
| With a reader for failover | ~$95–180 | ~$190 | ~$500 |

**Step 3 changes:**

- The version must be one Aurora supports, and Aurora lags community releases.
- Extensions are limited to Aurora's supported list. That isn't a problem if we stay on core features.
- max_connections follows the ACU range, so check it against the connection budget (section 6).

### E. Sharing an existing Omni Postgres instance

This means a separate database and role on an existing Omni Postgres. How well it fits depends entirely on what that instance is. We don't know what exists in cha-platform-infra.

**HIPAA fit:**

- We inherit the host's encryption, TLS and backups.
- Access control must separate us from the other databases on it: our own role with no rights elsewhere, and theirs with none on ours.
- If that instance holds real PHI, an error-tracker bug or credential leak sits next to PHI.
- Its backup retention policy may not match ours. Neither "delete after N days" nor "keep everything" is right for both.
- The 6-year audit log needs section 5 regardless.

**Operations:** least work for us if the instance already has working backups, restore tests, monitoring and on-call. Risks:

- Blast radius: an outage takes down both systems.
- Noisy neighbour: an error storm (high-case peaks of ~100+ writes/s) competes with the other workload for I/O and connections. The receiver's 429 rate limit helps, but it doesn't remove this risk.
- Version lock-in: we upgrade when they do.
- Maintenance windows are theirs, and a second team becomes involved.

**Cost per month (estimate):** near $0 extra at low and mid. At high, ~300 GB of extra data may force a bigger disk or instance on the shared host. Unknown until we know the host.

**Step 3 changes:** the Postgres version and extensions are whatever the host runs. Migrations run under a role limited to our database. Our connection budget must fit inside the host's max_connections.

## 3. Comparison

| | A. ECS + EBS | B. Fargate + EFS | C. EC2 self-managed | D. Aurora | E. Shared Omni |
|---|---|---|---|---|---|
| HIPAA fit | Good if built: KMS, TLS we manage, roles | Possible, but data-integrity risk | Good if built, same as A | Strongest, mostly built in | Depends on the host; PHI neighbour and policy conflicts |
| Operations | All ours; single-AZ; ECS volume quirks | All ours; NFS risks; fast restart | All ours; standard tooling | Mostly AWS | Mostly theirs; shared blast radius |
| Cost a month (low / mid / high) | ~$30 / $35 / $120 | ~$32 / $42 / $160+ | ~$30 / $35 / $120 | ~$50–90 / $105 / $330 | ~$0 / $0 / unknown |
| Step 3 impact | Free choice | Free choice, plus a latency test | Free choice | Aurora versions only | The host's version |
| Fits "not RDS"? | Yes | Yes | Yes | Very likely no | Yes, if the host isn't RDS |

## 4. Recommendation (conditional, provisional)

- **If RDS was rejected for cost:** C, or A if staying inside ECS matters more to the team. These are the cheapest on the AWS bill. Their cost moves to developer time: about 1 to 2 weeks of setup out of a 10 to 14 week plan, then a few hours a month.
- **If RDS was rejected for policy or control:** C. It gives full control of version, extensions, OS and backup tooling, without ECS placement constraints.
- **If the reason doesn't apply to Aurora:** D. Least work and the strongest built-in HIPAA posture. It costs more but buys back developer time.
- **If a well-run Omni Postgres exists, with backups, restore tests and on-call, and it holds no PHI or has strong separation:** E may be least work. Settle the noisy-neighbour and retention questions first.
- **B:** not recommended in any case.

**Default leaning if no answers arrive: C, a single instance with encrypted gp3, PITR to S3 via pgBackRest or WAL-G, and daily snapshots.** Reasons:

- It fits "not RDS" without doubt and is the cheapest at every volume.
- It avoids EFS's risks and the quirks of ECS-managed EBS volumes.
- Single-AZ is acceptable for a service that isn't patient-facing, if restores are tested.
- A standby can be added later if the RPO and RTO answers demand it.

This leaning is provisional. It should change if the answers point elsewhere, especially to D or E.

## 5. Audit log retention, for every option

Don't rely on database backups for 6-year retention. Snapshots and PITR windows are short, and Aurora caps automated backups at 35 days. A restore 5 years later would also need the matching Postgres version. Proposal (no code here):

- **Export.** A scheduled job (for example daily) exports new audit log entries in an open, version-independent format to a dedicated S3 bucket.
- **Lock.** Enable S3 Object Lock in compliance mode with a 6-year retention period. In compliance mode, nobody can delete the objects or shorten their retention before it ends, not even the account root. Compliance must sign off before it is turned on.
- **Encrypt.** Use a customer managed KMS key. Restrict the key and bucket policies so the export job can only write, and only named roles can read.
- **Lifecycle.** Move exports to colder storage (Glacier Deep Archive) after a set period. Note its 180-day minimum storage charge and its 12 to 48 hour retrieval time.
- **In the database.** The audit log stays in the database for the screens. No role used by the app or cleanup can delete or update it.
- **Restore test.** Retrieve a sample export and check it against the database, on a schedule and as part of step 9's checklist.
- **Cost.** About 6 GB over 6 years costs pennies a month in any storage class.

## 6. Effect on step 3 and later

- **Version.** Pin one Postgres major version with plenty of community support left, such as the newest major release that has had a few minor releases. Check the PostgreSQL versioning policy page, and for D, Aurora's supported list. Step 5's Docker Compose image must use exactly the same major version (ideally the same minor), so local tests match production.
- **Features.** Use only core features. Avoid extensions unless the chosen hosting supports them. Nothing in the current plan needs one.
- **Migrations.** Run Django migrations as a one-off ECS task under a migration role, before each deploy. Test them forward and back, as step 3 already requires. For E, the migration role is limited to our database.
- **Connections.** The budget is receiver tasks times workers, plus Celery worker concurrency, plus screens, plus migrations and admin. Keep it well under max_connections. Add a pooler such as PgBouncer only if the budget is exceeded. RDS Proxy is an RDS service, so it is excluded along with RDS.
- **Timezone.** UTC in the database and in Django.
- **Partitioning.** Time-based partitioning of events is optional and not needed at low or mid volume. At high volume (~1 M deletes a day during cleanup), it would turn cleanup into dropping old partitions and reduce vacuum load. Decide in step 6 if volume heads that way. It doesn't affect scrubbed_count.
- **Step 9.** The chosen option's TLS, encryption, backups and restore test, and section 5's exports, become checklist items.

## 7. Questions only the team or IT can answer

1. Why was RDS rejected: cost, policy, control, or a past incident? Does that reason also exclude Aurora, which is managed through RDS?
2. Are there existing Omni Postgres setups in cha-platform-infra? What runs them (EC2, containers, something else)? What are their backup, restore-test and on-call patterns? Do any hold PHI?
3. Is the AWS account covered by the AWS BAA, and which services may we use under it (EC2, EBS, ECS, Fargate, EFS, S3, KMS, Aurora)?
4. Who is on call for the database out of hours, if anyone?
5. What are the RPO and RTO targets for the error tracker? Is single-AZ with a tested restore acceptable?
6. What backup tooling already exists: AWS Backup vaults, Vault Lock, S3 Object Lock policies?
7. What is the event retention period? This is also a step 0 question, and it drives storage.
8. What is the VPC and subnet layout? Is the receiver inside the Omni Sentry App or its own service (another step 0 question)?
9. What is the KMS key policy, and who administers keys? Is there an internal certificate authority for Postgres TLS certificates?
10. What is the real expected volume of reports a day, and how large are error storms?
11. Are Savings Plans or Reserved Instances in use that would change these costs?
12. Will compliance approve S3 Object Lock in compliance mode for 6 years, knowing it can't be undone?

## 8. Prices used

All figures are for us-east-1, checked on 2026-12-18 by generic web search. They are estimates, mostly from third-party trackers. Verify them on the AWS pricing pages before deciding.

| Item | Price used | Note |
|---|---|---|
| EC2 t4g.medium (2 vCPU, 4 GiB) | $0.0336/h, ~$24.5/mo | On-demand |
| EC2 m7g.large (2 vCPU, 8 GiB) | $0.0816/h, ~$59.6/mo | On-demand |
| EBS gp3 | $0.08/GB-month | 3,000 IOPS and 125 MB/s included |
| EBS snapshots | ~$0.05/GB-month | Incremental; third-party |
| EFS Standard / One Zone | ~$0.30 / ~$0.16 per GB-month | Third-party, date unknown |
| Fargate Linux/ARM | ~$0.0324/vCPU-h, ~$0.00356/GB-h | From AWS per-second rates |
| Aurora Serverless v2 | ~$0.12/ACU-h Standard; ~$0.156–0.16 I/O-Optimized | Third-party; figures conflict |
| Aurora storage | $0.10/GB-month + $0.20 per million I/Os (Standard); $0.225/GB-month (I/O-Optimized) | Third-party |
| S3 Standard | ~$0.023/GB-month | General knowledge; verify |
| S3 Glacier Deep Archive | from $0.00099/GB-month | 2019 launch figure; verify |
| KMS customer managed key | $1/month + ~$0.03 per 10,000 requests | Third-party |

Sources:

- AWS pricing pages: [EBS](https://aws.amazon.com/ebs/pricing/), [Aurora](https://aws.amazon.com/rds/aurora/pricing/), [Fargate](https://aws.amazon.com/fargate/pricing/), [EFS](https://aws.amazon.com/efs/pricing/), [KMS](https://aws.amazon.com/kms/pricing/), [EC2 on-demand](https://aws.amazon.com/ec2/pricing/on-demand/), [S3 Glacier](https://aws.amazon.com/glacier/).
- Third-party trackers: [Holori](https://calculator.holori.com/aws?region=us-east-1), [DoiT](https://www.doit.com/compute/spot/us-east-1/m7g.large), [NetApp](https://www.netapp.com/blog/aws-cvo-blg-efs-pricing-explained/), [Bytebase](https://www.bytebase.com/blog/understanding-aws-aurora-pricing.md), [Vantage](https://vantage.sh/blog/fargate-pricing).

Monthly figures assume 730 hours a month and are rounded.
