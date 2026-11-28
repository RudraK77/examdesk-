# Exam Desk deployment and API load results

**Measured: 28 November 2026 · connected Android pilot 1.10.1 build 24.**

The Django API is live at https://examdesk-sync.onrender.com; `/health/` checks PostgreSQL readiness. Render Free and Neon Free run in Singapore. No paid plan was enabled. The signed Android build contains this HTTPS origin.

## Hosted HTTPS results

Ten distinct disposable Firebase identities were shared across 10, 50 and 100 virtual device clients. These are simulated devices, not student or Analytics counts. Each group ran three times, with three seconds of warmup and a nominal twenty-second measurement window. Clients attempted one request every five seconds in synchronized phases: poll, progress, twenty-edit batch, plan save and retry. Slow requests extended completion time and reduced the achieved rate.

| Virtual devices | Measured requests | Successful requests/s | Median | p95 | p99 | Failed requests |
|---:|---:|---:|---:|---:|---:|---:|
| 10 | 120 | 2.00 | 0.91 s | 1.46 s | 1.79 s | 0 (0.00%) |
| 50 | 548 | 7.93 | 3.75 s | 8.12 s | 8.89 s | 2 (0.36%) |
| 100 | 574 | 5.97 | 11.55 s | 15.49 s | 16.28 s | 0 (0.00%) |

Total: **1,242 measured requests; 2 HTTP 502 responses**. All other measured replies passed protocol/UID/acknowledgement checks. Latency percentiles describe valid successful replies; failed requests are counted separately. Warmup samples are retained in the CSV and excluded from this table.

**Interpretation:** the free deployment supports a pilot, but this burst workload becomes slow at higher concurrency. The test does not establish comfortable support for 100 simultaneous students. Keep the app’s offline-first queue; remeasure with distinct test identities and realistic staggered traffic before expanding the rollout. A 502 in these tests has no confirmed application exception root cause; it is recorded as a failed HTTP request rather than blamed on a specific component.

The server uses two Gunicorn workers with four threads each. Render reported a 0.15 CPU limit; Neon compute is fixed at 0.25 CU. Same-account writes use a row lock, so sharing identities affects concurrency. Timings include the Mac, internet, TLS, API and database. They are not database query times.

## Correctness and Android checks

- 39 Django tests passed on PostgreSQL, including concurrent devices, duplicate uploads, account isolation, rollback, pagination, database URL validation and bounded queries for fifty-edit batches.
- 20 Flutter tests passed. Analyzer found no errors/warnings; 38 informational framework/style notices remain.
- Actual Firebase tokens passed the public API. Missing/invalid tokens were rejected; repeat upload, two-device field merge and account isolation passed.
- Android API 36 emulator: online bookmark/plan sync, another installation’s update, offline process restart, queued edit, offline sign-out and reconnect upload passed against the hosted service. The queued edit was verified in PostgreSQL.
- The load harness verified the first 80 virtual installations and their 1,760 scripted operation receipts before its strict all-requests-success assertion stopped at an HTTP 502. Remaining load data was not audited after cleanup. This load run is not labeled a complete correctness pass.
- Confirmed disposable identities and their sync rows were removed. An independent audit started after cleanup and could not inspect deleted records; no full-load database audit is claimed.
- APK: 20,277,576 bytes, Android 7+ ARM64, same distribution signing certificate/package, version 1.10.1/code 24. Updating the prior signed 1.9 APK succeeded and the sign-in gate was visible. The APK and native libraries passed 16 KB alignment checks.

## Batch-write improvement

The API now loads each changed record once and writes final progress/plan states in bulk while preserving every operation receipt and sequence. PostgreSQL account locking still encloses the whole transaction. Tests cover fifty distinct questions, repeated changes to the same question, a plan save followed by deletion, identical replay, and rollback if receipt storage fails.

Earlier exploratory hosted results are retained in the JSON for transparency. They included a host suspension/network interruption and differ in achieved request mix, so they must not be used to claim a precise latency reduction percentage.

## Separate local benchmark before the optimization

On the same 8-logical-CPU Mac, Gunicorn 2 × 4 and native PostgreSQL 17.11 handled 6,000 measured requests from 100 synthetic accounts paced at one request/second each, with zero failures and a pooled p95 of 202.58 ms across three twenty-second runs. It verified 580 seeded accounts and 24,609 committed operation receipts across the complete test set. This was loopback HTTP with synthetic RSA test certificates and no Google certificate network fetch. It is a historical local result, not the deployed API’s performance. The uncapped exploratory local run also returned expected rate-limit HTTP 429 responses, retained in its separate raw report.

## Deployment and operating limits

- Service: https://dashboard.render.com/web/srv-dc5bitsipgvc73booteg
- Database: https://console.neon.tech/app/projects/orange-hill-57180412
- Deployed API commit: `721600b673d3e63c7dc01bfe327b105de9f7029c` on `deploy/api-20261128`. Automatic deploys are off. Later documentation-only branch commits do not imply a redeploy.
- Runtime database role has no superuser/create-database/create-role permissions. Owner credentials are used only for startup migrations. Public database connections verify TLS certificates. Private settings and signing keys are excluded from source/downloads.
- Render Free can sleep after fifteen minutes without traffic; the next request can take about a minute. Deliberate cold-start latency was not measured here. See [Render free instance limits](https://render.com/docs/free). Phone edits remain queued if the first request times out.
- No paid hosting, always-on guarantee, production uptime claim or distinct-student capacity claim is made. Registered accounts, opted-in Analytics activity, APK downloads and synthetic load clients are different metrics.
- Test signups use reserved `@example.test` addresses and do not send Analytics events. Known test identities were removed. One early interrupted signup could not be reconciled because its email was not retained. Exclude reserved test addresses from real registration totals and inspect Firebase Authentication for any leftover test entry.

The accompanying JSON contains the exact aggregates; the CSV contains per-request durations/statuses without emails, UIDs, tokens, passwords or database connection strings.
