# Django + PostgreSQL progress synchronization

Version **1.10.1 build 24** connects the Android app to **https://examdesk-sync.onrender.com**. Django runs on Render Free in Singapore and PostgreSQL 17 runs on Neon Free in Singapore. Firebase registration and optional Analytics continue independently. The earlier build 23 preview remains local-only; students need build 24 for hosted synchronization.

The library remains available offline after the initial Firebase sign-in. Bookmarks, revision flags and saved plans are written to encrypted phone storage first and synchronized when connected. Original PDFs remain optional downloads. See `PERFORMANCE.md` for measured results and limitations.

## Runtime

Firebase email/password sign-in → native Flutter client → encrypted account-specific outbox → HTTPS Django JSON API → PostgreSQL. The study library stays bundled and works offline. Background upload means retrying while the app is open, on foreground return, and after local changes; no closed-app background worker is claimed.

The API uses Google's `google-auth` library and cached public Firebase signing certificates to verify the token signature, project audience, issuer, subject and expiry (with five seconds of bounded clock tolerance). No password, Firebase ID token, administrator key, email address or raw planner prompt is stored in the sync tables. Operational progress synchronization is separate from optional Analytics consent. A signed ID token can remain valid until its expiry; immediate administrator revocation checking is not implemented by this public-certificate verifier.

## Data and protocol

- `SyncAccount`: Firebase UID and monotonically increasing server revision.
- `SyncDevice`: per-account installation UUID and acknowledged local sequence.
- `SyncOperation`: unique device/sequence receipt and canonical payload hash. Identical retries have no second effect; changed payloads using an old sequence return 409.
- `CloudProgress`: one row per account/question, separate bookmark/revised flags and revision. False values are retained for other devices to receive removals.
- `SavedPlan`: account/plan UUID, validated subject/exam/time/question configuration, revision and deletion tombstone. Opening a plan rebuilds its saved question set using current revision progress; the original minute-by-minute schedule is not frozen.

`POST /api/v1/sync/` accepts a Bearer Firebase ID token and `{installation, cursor, operations}`. It accepts at most 50 operations; the app sends 20. Operations must be contiguous after the last acknowledgement. Requests apply atomically under a PostgreSQL account-row lock. Separate accounts have separate locks. Question and plan contents are validated against the bundled catalog.

Response: `{protocol:1, user, acknowledged, cursor, hasMore, changes}`. Changed records are returned in revision order, at most 250 per page. The client keeps unacknowledged edits over downloaded data. Operations accepted later by the server win when two devices change the same field; different fields merge. This is a documented last-accepted-write rule, not a clock-based last-edit rule. All-or-nothing transactions and operation receipts preserve retries after a lost reply.

`GET /health/` checks database readiness. Set `EXAMDESK_API_ONLY=1` to expose only these two routes; earlier Django website/password-login routes remain in source but are not part of this API deployment. Browser cookies never authorize sync.

## Existing installations

Keep the application ID and distribution key. At first launch, the app imports the current Firebase UID's old localStorage bookmarks/revision marks into the encrypted queue once. It keeps a localStorage mirror for compatibility with the previous APK. Earlier unscoped data still requires an explicit import choice and is retained. Accounts have separate AES-GCM-encrypted atomic files in Android no-backup storage. Tokens are requested from the Firebase SDK for each upload and are not copied into this cache. Uninstall/clear-data removes unsynchronized changes.

## Local API with PostgreSQL

Create an isolated PostgreSQL database, then set `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGPASSWORD` and `EXAMDESK_FIREBASE_PROJECT=exam-desk-b63f0` as appropriate. Install `requirements.txt` into a virtual environment. Run:

```sh
python manage.py migrate
EXAMDESK_API_ONLY=1 python manage.py runserver 127.0.0.1:8771
```

For local emulator testing, use `--dart-define=EXAMDESK_SYNC_URL=http://10.0.2.2:8771`. This address is for the emulator only and is not suitable for a WhatsApp community APK.

## Container setup

Copy `.env.example` to `.env`; replace all three secret placeholders with independent random values. Generate the Django secret with `python -c 'import secrets; print(secrets.token_urlsafe(64))'`. Set allowed hosts before deployment. With Docker Compose installed:

```sh
docker compose up --build -d
docker compose logs api
```

The API runs as a non-root container user. PostgreSQL stays on the private container network, with a persistent volume; the application database role has no superuser/create-role/create-database privileges. The sample API port binds only to localhost. A public deployment needs an HTTPS reverse proxy or platform TLS, an allowed public hostname, and correctly managed proxy headers. Use `PGSSLMODE=verify-full` and the provider's CA configuration for external managed PostgreSQL. A certificate verification failure must be fixed, not bypassed.

For a platform-managed database, supply `DATABASE_URL`; the Compose database is optional. PostgreSQL URL credentials are decoded using libpq, public connections require verified TLS with the CA bundle, and persistent connections include health checks. Server-side cursors are disabled for pooled URLs. The hosted runtime uses a limited read/write `examdesk_app` role without superuser/create-database/create-role privileges. `MIGRATION_DATABASE_URL` uses the owner connection only during startup migrations and is removed from the Gunicorn environment afterward. Keep both URLs in the hosting provider's secret environment settings.

The public service was created on the free Render plan with automatic deploys off. `render.yaml` records the intended settings; code is on the separate `deploy/api-20261128` branch of the existing repository. `RENDER_EXTERNAL_HOSTNAME` supplies the allowed hostname. The Render service built and ran the Docker image; no local Docker installation is required for that deployed check. No paid plan or billing upgrade was enabled.

Render Free can sleep after 15 minutes without inbound traffic. The first sync after a sleep may take about a minute; the app keeps edits on the phone and retries. This free pilot is not an always-on service or an uptime guarantee. See https://render.com/docs/free for current provider limits. Monitor Neon and Render usage in the owner's dashboards.

## Connect the community APK

After the backend is online and `/health/` reports `postgresql`, build with the existing private distribution signing configuration:

```sh
python build_share_apk.py --signing-config /secure/path/signing.json --sync-url https://examdesk-sync.onrender.com --build-number 24 --output build/Exam-Desk-WhatsApp.apk
```

Public builds accept HTTPS origins. Loopback HTTP builds require the explicit `--allow-local-sync` test option. The server address is configured by the maintainer and does not appear as an extra student sign-in field. Before publishing, verify token authentication, an update from the previous APK, an offline/reconnect cycle and another device's progress. The local-only build must not be described as deployed cross-device sync.

## Operations

Back up PostgreSQL regularly using `pg_dump -Fc`, keep backups private and test restoration. Server revision history and operation receipts must be restored together. Do not purge receipts or tombstones while old devices may retry them. Restoring a backup older than a device's cursor triggers a safe 409 rather than silently overwriting progress; a controlled reconciliation procedure is needed in that situation. An account deletion must delete its sync rows as well as the Firebase identity; Firebase does not automatically remove this separate PostgreSQL data.

Monitor API errors and latency, database storage, and readiness. `PERFORMANCE.md` separates hosted HTTPS tests from local measurements. Synthetic load clients are not student counts or Analytics users. Analytics continues to count opted-in activity separately from registrations and sync account rows. Expired rate-limit records can be removed with `python manage.py clear_auth_attempts`; retain retry receipts and deletion tombstones.

## Verification

See TEST-REPORT.md and `backend/test_cloud_sync.py`, `test/cloud_sync_test.dart`, `tests/cloud-sync.cjs`. Tests cover real RSA token signatures with test certificates, wrong project/issuer/expiry, account isolation, atomic failures, retries, deletion propagation, pagination, PostgreSQL concurrency, local persistence and plan controls.

For a compact backend-only archive, run `python manage.py test backend.test_cloud_sync` with an isolated development database role allowed to create a test database. The production application role intentionally has no create-database privilege. The complete source archive also contains the older web interface and its full test suite. `requirements.lock` records the tested Python dependency versions and is used by the container build.
