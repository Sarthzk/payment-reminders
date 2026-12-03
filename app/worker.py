"""Delivery worker (arq). Run: arq app.worker.WorkerSettings"""
import logging
import time

from arq import Retry
from arq.connections import RedisSettings
from sqlalchemy import text

from app import config
from app.db import engine, init_schema
from app.notifier import LogNotifier, PermanentError, RateLimited, TelegramNotifier, TransientError

log = logging.getLogger("worker")
MAX_TRIES = 5
SENDS_PER_SEC = 25  # Telegram allows ~30 msg/s per bot; stay under it


async def _mark(nid: str, status: str, error: str | None = None, attempts: int | None = None) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(
            "UPDATE notifications SET status=:s, last_error=:e, attempts=COALESCE(:a, attempts), "
            "sent_at = CASE WHEN :s='sent' THEN now() ELSE sent_at END WHERE id=:id"),
            {"s": status, "e": error, "a": attempts, "id": nid})


async def send_reminder(ctx, nid: str) -> str:
    async with engine.connect() as conn:
        row = (await conn.execute(text(
            "SELECT n.status, n.cycle, r.payee_name, r.amount, r.currency, r.active, r.deleted_at AS r_deleted, "
            "u.telegram_chat_id, "
            "EXISTS (SELECT 1 FROM payments p WHERE p.reminder_id = r.id AND p.cycle = n.cycle) AS paid "
            "FROM notifications n JOIN reminders r ON r.id = n.reminder_id JOIN users u ON u.id = r.user_id "
            "WHERE n.id = :id"), {"id": nid})).mappings().first()
    if not row or row["status"] != "pending":
        return "noop"  # duplicate delivery of the same job: safe to ignore
    if row["r_deleted"] or not row["active"] or row["paid"]:
        await _mark(nid, "skipped", "deleted, paused or already paid")
        return "skipped"
    if not row["telegram_chat_id"]:
        await _mark(nid, "failed", "user has no telegram_chat_id")
        return "failed"

    # tiny token bucket: at most SENDS_PER_SEC sends per wall-clock second across all workers
    redis = ctx["redis"]
    sec_key = f"tg:{int(time.time())}"
    if await redis.incr(sec_key) > SENDS_PER_SEC:
        await redis.expire(sec_key, 5)
        raise Retry(defer=1)
    await redis.expire(sec_key, 5)

    tries = ctx.get("job_try", 1)
    text_msg = f"Reminder: pay {row['payee_name']} {row['currency']} {row['amount']} (due {row['cycle']})"
    try:
        await ctx["notifier"].send(row["telegram_chat_id"], text_msg)
    except PermanentError as e:
        await _mark(nid, "failed", str(e), tries)  # retrying a blocked bot is pointless
        return "failed"
    except RateLimited as e:
        raise Retry(defer=e.retry_after)  # provider told us how long to wait; does not burn a real failure
    except TransientError as e:
        if tries >= MAX_TRIES:
            await _mark(nid, "failed", f"gave up after {tries} tries: {e}", tries)
            return "failed"
        await _mark(nid, "pending", str(e), tries)
        raise Retry(defer=2 ** tries)  # exponential backoff: 2s, 4s, 8s, 16s
    await _mark(nid, "sent", None, tries)
    return "sent"


async def startup(ctx):
    await init_schema()
    ctx["notifier"] = TelegramNotifier(config.TELEGRAM_BOT_TOKEN) if config.TELEGRAM_BOT_TOKEN else LogNotifier()


class WorkerSettings:
    functions = [send_reminder]
    on_startup = startup
    redis_settings = RedisSettings.from_dsn(config.REDIS_URL)
    max_tries = MAX_TRIES + 5  # headroom: rate-limit retries shouldn't consume the failure budget
    max_jobs = 50
