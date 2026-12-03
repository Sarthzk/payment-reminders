# Payment Reminders (1M-user design + working build)

Reminds users to pay monthly **staff salaries** (cook, cleaner, driver, dog-walker) and **bills** (rent, electricity).
Reminders are one model with a `category`, so adding "maid" or "internet bill" needs no code change.

## Run it
```bash
cp .env.example .env                       # optional: add TELEGRAM_BOT_TOKEN for real delivery (else a log notifier prints)
docker compose up --build                  # Postgres + Redis + API (:8000/docs) + worker + scheduler
```
Local dev: `docker compose up -d postgres redis`, then `python3 -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest` (27 tests; also run in CI).
Try it: `POST /v1/users` (with your Telegram `telegram_chat_id`), then `POST /v1/users/{id}/reminders` with header `X-User-Id`.

## Architecture
```
 clients -> [LB] -> API (stateless FastAPI, N replicas) -> Postgres (source of truth)
                                                              ^
                           Scheduler (N replicas, SKIP LOCKED) |
                                  | enqueue(notification_id)   |
                                  v                            |
                            Redis (arq queue + rate limits) -> Workers (N) -> Notifier -> Telegram
```

## 1. Data model and CRUD
| Table | Purpose |
|---|---|
| `users` | tz (IANA), `telegram_chat_id`, soft delete |
| `reminders` | category, payee, amount, `due_day` (1-31), `remind_days_before` (0-7), `remind_time`, **`next_fire_at` (UTC)**, `next_cycle`, `active`, `version` |
| `notifications` | one row per delivery, **UNIQUE(reminder_id, cycle)** |
| `payments` | "paid" marker per cycle, **UNIQUE(reminder_id, cycle)** |

- **Soft delete** everywhere: a stray tap can't destroy a payment history, and delivery history stays queryable.
- **Optimistic locking** (`version` + `If-Match`): two devices editing the same reminder get a 409 instead of a silent overwrite.
- **Idempotent create** (`Idempotency-Key`): a mobile client retrying on a flaky network doesn't create duplicates.
- **Cursor (keyset) pagination**: stays fast at page 10,000; OFFSET does not.
- Changing the user's timezone or a schedule field **recomputes `next_fire_at`**, because it is stored in UTC.

## 2. APIs (`/v1`)
| Endpoint | Logic |
|---|---|
| `POST/GET/PATCH/DELETE /users[/{id}]` | profile; deleting a user also stops all their reminders |
| `POST /users/{uid}/reminders` | validates, computes first `next_fire_at` |
| `GET /users/{uid}/reminders?category=&cursor=&limit=` | keyset-paginated, filterable |
| `GET/PATCH/DELETE /reminders/{id}` | PATCH recomputes schedule + version check; DELETE is soft |
| `POST /reminders/{id}/pause` and `/resume` | cook on leave; resume recomputes from *now* so no burst of stale reminders |
| `POST /reminders/{id}/payments` | marks a cycle paid (409 if duplicate); the worker then skips that cycle's reminder |
| `GET /reminders/{id}/notifications` | delivery history for support/debugging |
| `GET /healthz` | liveness + DB check |

Auth is an `X-User-Id` header for the demo (**shortcut**; production uses JWT, e.g. Supabase Auth). Other users' reminders return 404, not 403, so existence isn't leaked.

## 3. Scheduling (the core design)
**No per-reminder cron job.** 6M timers don't scale. Each reminder stores a precomputed `next_fire_at`, and a scheduler asks "what is due?":

```sql
SELECT ... FROM reminders WHERE active AND deleted_at IS NULL AND next_fire_at <= now()
ORDER BY next_fire_at LIMIT 1000 FOR UPDATE SKIP LOCKED
```
backed by a **partial index** on `next_fire_at`, so cost is proportional to what's due, not the table size. In one transaction it inserts the notification (`ON CONFLICT DO NOTHING`) and advances `next_fire_at` to the next month; **after commit** it enqueues to Redis.

- **Multiple schedulers are safe**: `SKIP LOCKED` stops two replicas claiming the same row; the UNIQUE constraint is the backstop.
- **Crash safety**: commit happens before enqueue. If the scheduler dies in between, a **sweeper** re-enqueues `pending` rows older than 5 min. The arq job id is the notification id, so duplicates collapse. Net effect: *at-least-once delivery, deduplicated*.
- **Time math** (`app/schedule.py`, pure + unit-tested): `due_day=31` clamps to Feb 28/29; lead time can cross a month boundary; the user's local `remind_time` is converted to UTC through their IANA timezone (so DST is handled).
- **Workers**: arq retries transient failures with exponential backoff (2/4/8/16s, max 5). Permanent errors (blocked bot) fail immediately. A provider 429 honours `retry_after`. A Redis token bucket keeps sends under Telegram's ~30/s.

### Measured, not guessed (`scripts/bench.py`, laptop, Postgres 16 in Docker)
With **300,000 reminders all due at once**:
- Due-batch query (1000 rows): **0.35 ms**, an index scan on the partial index, no sort or table scan.
- One scheduler drains them at **~30,000 notifications/s**. The first version did ~2,300/s with 2 round trips per row; moving to two set-based statements per batch (`unnest`) made it ~13x faster.
- This excludes the Redis enqueue and the provider call, so delivery, not scheduling, is the limit. Scheduler replicas add capacity because `SKIP LOCKED` partitions the work.

### Scale math
1M users x ~6 reminders = **~6M reminders -> ~6M messages/month**. Load is bursty (1st-5th of the month, ~9am): assume 25% of a month's messages in one hour = **~420 sends/s**.
- Postgres: due-row reads via partial index in batches of 1000: trivial. Writes are small. Partition `notifications` by month if it grows.
- API/workers are stateless and scale horizontally. Add read replicas for `GET`s.
- **The real bottleneck is the provider**: one Telegram bot caps near 30/s. Production would use push (FCM/APNs), WhatsApp or SMS behind the same `Notifier` interface, and add random jitter to `remind_time` to flatten the 9:00 spike.

## 4. Services and why
| Service | Why |
|---|---|
| **PostgreSQL** | relational data, UNIQUE constraints give idempotency, `SKIP LOCKED` gives a safe multi-scheduler claim, partial indexes |
| **Redis + arq** | durable async queue with retries/backoff, plus cheap atomic counters for rate limiting. arq is small and asyncio-native |
| **FastAPI + Pydantic** | validation at the boundary, auto OpenAPI docs, async I/O |
| **Telegram Bot API** | free, real notification for the demo; sits behind `Notifier` so it's swappable |
| **Docker Compose** | one command to run the dependencies |

## 5. Validation and error handling
- **Pydantic at the boundary**: amount > 0 (max 2 decimals), due_day 1-31, days_before 0-7, payee 1-80 chars, ISO currency, enum category, real IANA timezone, unknown fields rejected. **DB CHECK constraints** repeat the key rules as a second line of defence.
- **All errors are RFC 7807** `application/problem+json`: 401/403 auth, 404, 409 (duplicate payment / version conflict), 422 (with per-field errors), 429 (rate limit, `Retry-After`), 500 (generic message + request id; stack trace only in logs).
- **Rate limiting** per client IP in Redis; it **fails open** so a Redis outage can't take the API down.
- **Payment cycle check**: you can only mark a real due date of that reminder as paid.

## Shortcuts taken (1-hour build) and the production path
- Header auth -> JWT. Plain `schema.sql` -> Alembic migrations before the first schema change.
- Telegram only -> multi-channel with per-user preference and fallback.
- Not built: UI, observability (metrics on queue depth, sweep counts, failure rate), dead-letter review, notification quiet hours.
- Worker retries: waiting on the rate limit never counts as a failure (arq `max_tries` is set very high); only real send failures count, in `notifications.attempts` (max 5).
