"""Scheduler: finds due reminders, records one notification per (reminder, cycle), hands delivery to workers.

Safe to run as N replicas: FOR UPDATE SKIP LOCKED means two schedulers never claim the same row,
and UNIQUE(reminder_id, cycle) means even a double-claim can't create two notifications.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import text

from app import config
from app.db import engine, init_schema
from app.schedule import next_fire_at

log = logging.getLogger("scheduler")
BATCH = 1000


async def tick(enqueue, now: datetime | None = None, batch: int = BATCH) -> int:
    """Process one batch of due reminders. Returns how many notifications were created."""
    now = now or datetime.now(timezone.utc)
    new_ids: list[str] = []
    async with engine.begin() as conn:
        rows = (await conn.execute(text(
            "SELECT r.id, r.next_cycle, r.due_day, r.remind_days_before, r.remind_time, u.timezone "
            "FROM reminders r JOIN users u ON u.id = r.user_id "
            "WHERE r.active AND r.deleted_at IS NULL AND u.deleted_at IS NULL AND r.next_fire_at <= :now "
            "ORDER BY r.next_fire_at LIMIT :batch FOR UPDATE OF r SKIP LOCKED"), {"now": now, "batch": batch})).mappings().all()
        if rows:
            ids = [r["id"] for r in rows]
            cycles = [r["next_cycle"] for r in rows]
            nexts = [next_fire_at(r["due_day"], r["remind_days_before"], r["remind_time"], r["timezone"], now) for r in rows]
            # two set-based statements per batch instead of 2 round trips per row (~10x faster, see scripts/bench.py)
            new_ids = [str(i) for i in (await conn.execute(text(
                "INSERT INTO notifications (reminder_id, cycle) "
                "SELECT * FROM unnest(CAST(:r AS uuid[]), CAST(:c AS date[])) "
                "ON CONFLICT (reminder_id, cycle) DO NOTHING RETURNING id"), {"r": ids, "c": cycles})).scalars().all()]
            await conn.execute(text(
                "UPDATE reminders r SET next_fire_at = v.f, next_cycle = v.c "
                "FROM unnest(CAST(:ids AS uuid[]), CAST(:f AS timestamptz[]), CAST(:c AS date[])) AS v(id, f, c) "
                "WHERE r.id = v.id"), {"ids": ids, "f": [n[0] for n in nexts], "c": [n[1] for n in nexts]})
    # Enqueue only AFTER commit: a crash here leaves 'pending' rows, which sweep() re-enqueues.
    for nid in new_ids:
        await enqueue(nid)
    return len(new_ids)


async def sweep(enqueue, older_than: timedelta = timedelta(minutes=5), now: datetime | None = None) -> int:
    """Re-enqueue notifications stuck 'pending' (scheduler crashed between commit and enqueue)."""
    now = now or datetime.now(timezone.utc)
    async with engine.connect() as conn:
        ids = (await conn.execute(text("SELECT id FROM notifications WHERE status='pending' AND created_at < :t LIMIT 1000"),
                                  {"t": now - older_than})).scalars().all()
    for nid in ids:
        await enqueue(str(nid))  # job id is the notification id, so arq ignores it if already queued
    return len(ids)


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    await init_schema()
    pool = await create_pool(RedisSettings.from_dsn(config.REDIS_URL))

    async def enqueue(nid: str):
        await pool.enqueue_job("send_reminder", nid, _job_id=nid)

    while True:
        try:
            # drain: if a full batch came back there is probably more due right now
            while await tick(enqueue) >= BATCH:
                pass
            await sweep(enqueue)
        except Exception:
            log.exception("scheduler tick failed; will retry next interval")
        await asyncio.sleep(60)


if __name__ == "__main__":
    asyncio.run(main())
