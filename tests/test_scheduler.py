from datetime import datetime, timedelta, timezone

import pytest
from arq import Retry
from sqlalchemy import text

from app import scheduler, worker
from app.db import engine
from app.notifier import LogNotifier, PermanentError, TransientError
from tests.conftest import REMINDER


class FakeRedis:
    def __init__(self): self.n = {}
    async def incr(self, k): self.n[k] = self.n.get(k, 0) + 1; return self.n[k]
    async def expire(self, k, s): pass


async def make_due_reminder(client, user, hdr):
    c = (await client.post(f"/v1/users/{user['id']}/reminders", json=REMINDER, headers=hdr)).json()
    async with engine.begin() as conn:  # time-travel: make it due right now
        await conn.execute(text("UPDATE reminders SET next_fire_at = now() - interval '1 minute' WHERE id=:i"), {"i": c["id"]})
    return c


async def count(table="notifications"):
    async with engine.connect() as conn:
        return (await conn.execute(text(f"SELECT count(*) FROM {table}"))).scalar()


async def test_tick_creates_one_notification_and_advances(client, user, hdr):
    c = await make_due_reminder(client, user, hdr)
    queued = []
    async def enqueue(n): queued.append(n)
    assert await scheduler.tick(enqueue) == 1
    assert len(queued) == 1
    after = (await client.get(f"/v1/reminders/{c['id']}", headers=hdr)).json()
    assert after["next_fire_at"] > datetime.now(timezone.utc).isoformat()  # moved to a future cycle


async def test_tick_is_idempotent(client, user, hdr):
    c = await make_due_reminder(client, user, hdr)
    async def enqueue(n): pass
    await scheduler.tick(enqueue)
    async with engine.begin() as conn:  # simulate a second scheduler re-claiming the same cycle
        await conn.execute(text("UPDATE reminders SET next_fire_at = now() - interval '1 minute', "
                                "next_cycle = (SELECT cycle FROM notifications LIMIT 1) WHERE id=:i"), {"i": c["id"]})
    assert await scheduler.tick(enqueue) == 0
    assert await count() == 1


async def test_paused_and_deleted_are_not_picked(client, user, hdr):
    c = await make_due_reminder(client, user, hdr)
    await client.post(f"/v1/reminders/{c['id']}/pause", headers=hdr)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE reminders SET next_fire_at = now() - interval '1 minute'"))
    async def enqueue(n): pass
    assert await scheduler.tick(enqueue) == 0


async def test_sweep_requeues_stale_pending(client, user, hdr):
    await make_due_reminder(client, user, hdr)
    async def noop(n): pass
    await scheduler.tick(noop)
    queued = []
    async def enqueue(n): queued.append(n)
    assert await scheduler.sweep(enqueue) == 0  # too fresh
    assert await scheduler.sweep(enqueue, now=datetime.now(timezone.utc) + timedelta(minutes=10)) == 1


async def _pending_nid(client, user, hdr):
    await make_due_reminder(client, user, hdr)
    ids = []
    async def enqueue(n): ids.append(n)
    await scheduler.tick(enqueue)
    return ids[0]


async def _status(nid):
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT status FROM notifications WHERE id=:i"), {"i": nid})).scalar()


async def test_worker_sends_and_is_idempotent(client, user, hdr):
    nid = await _pending_nid(client, user, hdr)
    n = LogNotifier()
    ctx = {"notifier": n, "redis": FakeRedis()}
    assert await worker.send_reminder(ctx, nid) == "sent"
    assert await worker.send_reminder(ctx, nid) == "noop"  # duplicate job: no second message
    assert len(n.sent) == 1 and await _status(nid) == "sent"


async def test_worker_skips_if_already_paid(client, user, hdr):
    nid = await _pending_nid(client, user, hdr)
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO payments (reminder_id, cycle) SELECT reminder_id, cycle FROM notifications"))
    n = LogNotifier()
    assert await worker.send_reminder({"notifier": n, "redis": FakeRedis()}, nid) == "skipped"
    assert n.sent == []


class Boom:
    def __init__(self, exc): self.exc = exc
    async def send(self, chat_id, text): raise self.exc


async def test_permanent_error_fails_without_retry(client, user, hdr):
    nid = await _pending_nid(client, user, hdr)
    assert await worker.send_reminder({"notifier": Boom(PermanentError("blocked")), "redis": FakeRedis()}, nid) == "failed"
    assert await _status(nid) == "failed"


async def test_transient_error_retries_then_gives_up(client, user, hdr):
    nid = await _pending_nid(client, user, hdr)
    ctx = {"notifier": Boom(TransientError("503")), "redis": FakeRedis()}
    for _ in range(worker.MAX_TRIES - 1):  # failures are counted in the DB, not by arq's job_try
        with pytest.raises(Retry):
            await worker.send_reminder(ctx, nid)
        assert await _status(nid) == "pending"
    assert await worker.send_reminder(ctx, nid) == "failed"
    assert await _status(nid) == "failed"


class OverLimitRedis(FakeRedis):
    async def incr(self, k): return worker.SENDS_PER_SEC + 1


async def test_rate_limit_waits_do_not_use_up_attempts(client, user, hdr):
    nid = await _pending_nid(client, user, hdr)
    n = LogNotifier()
    ctx = {"notifier": n, "redis": OverLimitRedis()}
    for _ in range(worker.MAX_TRIES * 3):  # far more waits than allowed real failures
        with pytest.raises(Retry):
            await worker.send_reminder(ctx, nid)
    assert await _status(nid) == "pending" and n.sent == []
    assert await worker.send_reminder({"notifier": n, "redis": FakeRedis()}, nid) == "sent"


async def test_deleted_user_is_not_picked_or_sent(client, user, hdr):
    await make_due_reminder(client, user, hdr)
    async with engine.begin() as conn:  # the half-finished delete: user marked deleted, reminders still active
        await conn.execute(text("UPDATE users SET deleted_at = now()"))
    async def enqueue(n): pass
    assert await scheduler.tick(enqueue) == 0


async def test_worker_skips_if_user_deleted_after_scheduling(client, user, hdr):
    nid = await _pending_nid(client, user, hdr)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE users SET deleted_at = now()"))
    n = LogNotifier()
    assert await worker.send_reminder({"notifier": n, "redis": FakeRedis()}, nid) == "skipped"
    assert n.sent == []
