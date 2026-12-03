"""Scale check: seed N due reminders, drain them with the real scheduler tick, report throughput.
WARNING: truncates the tables in DATABASE_URL. Usage: python scripts/bench.py 500000
"""
import asyncio
import sys
import time

from sqlalchemy import text

from app import scheduler
from app.db import engine, init_schema


async def main(n: int) -> None:
    await init_schema()
    async with engine.begin() as c:
        await c.execute(text("TRUNCATE payments, notifications, reminders, users CASCADE"))
        t = time.time()
        await c.execute(text("INSERT INTO users (id, name, timezone, telegram_chat_id) "
                             "SELECT gen_random_uuid(), 'u'||g, 'Asia/Kolkata', g FROM generate_series(1, :u) g"), {"u": n // 6 + 1})
        await c.execute(text(
            "INSERT INTO reminders (user_id, category, payee_name, amount, due_day, remind_days_before, next_fire_at, next_cycle) "
            "SELECT u.id, (ARRAY['cook','cleaner','driver','dog_walker','rent','electricity'])[1 + (g % 6)], 'payee', 1000, "
            "1 + (g % 28), 1, now() - (g % 3600) * interval '1 second', current_date "
            "FROM (SELECT id, row_number() OVER () rn FROM users) u, generate_series(1, 6) g LIMIT :n"), {"n": n})
        await c.execute(text("ANALYZE reminders"))
    print(f"seeded {n:,} due reminders in {time.time() - t:.1f}s")

    async with engine.connect() as c:
        plan = (await c.execute(text(
            "EXPLAIN (ANALYZE, COSTS OFF) SELECT id FROM reminders WHERE active AND deleted_at IS NULL "
            "AND next_fire_at <= now() ORDER BY next_fire_at LIMIT 1000 FOR UPDATE SKIP LOCKED"))).scalars().all()
    print("due-batch query plan:\n  " + "\n  ".join(plan))

    queued = 0
    async def enqueue(_): 
        nonlocal queued; queued += 1
    t = time.time()
    while await scheduler.tick(enqueue):
        pass
    dt = time.time() - t
    print(f"scheduler drained {queued:,} notifications in {dt:.1f}s -> {queued / dt:,.0f}/s on ONE scheduler (no Redis enqueue cost)")


asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 100000))
