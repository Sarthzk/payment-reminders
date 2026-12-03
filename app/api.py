import base64
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db import get_conn
from app.errors import Problem
from app.schedule import due_date_for, next_fire_at
from app.schemas import Category, PaymentIn, ReminderIn, ReminderPatch, UserIn, UserPatch

router = APIRouter(prefix="/v1")

REMINDER_COLS = ("id, user_id, category, payee_name, amount, currency, due_day, remind_days_before, "
                 "remind_time, next_fire_at, next_cycle, active, version, created_at, updated_at")


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _user(conn, uid: UUID) -> dict:
    row = (await conn.execute(text("SELECT id, name, timezone, telegram_chat_id, created_at FROM users "
                                   "WHERE id=:id AND deleted_at IS NULL"), {"id": uid})).mappings().first()
    if not row:
        raise Problem(404, "User not found", f"No user {uid}.")
    return dict(row)


async def auth(uid: UUID, x_user_id: UUID | None = Header(default=None)) -> UUID:
    # shortcut: header stands in for auth; production = JWT, and uid comes from the token
    if x_user_id is None:
        raise Problem(401, "Unauthorized", "Send your user id in the X-User-Id header.")
    if x_user_id != uid:
        raise Problem(403, "Forbidden", "You can only access your own resources.")
    return uid


async def _reminder_for_user(conn, rid: UUID, x_user_id: UUID | None) -> dict:
    row = (await conn.execute(text(f"SELECT {REMINDER_COLS} FROM reminders WHERE id=:id AND deleted_at IS NULL"),
                              {"id": rid})).mappings().first()
    if not row:
        raise Problem(404, "Reminder not found", f"No reminder {rid}.")
    if x_user_id is None:
        raise Problem(401, "Unauthorized", "Send your user id in the X-User-Id header.")
    if row["user_id"] != x_user_id:
        # 404 not 403: don't reveal that someone else's reminder exists
        raise Problem(404, "Reminder not found", f"No reminder {rid}.")
    return dict(row)


# ---------- users ----------
@router.post("/users", status_code=201)
async def create_user(body: UserIn, conn=Depends(get_conn)):
    row = (await conn.execute(text("INSERT INTO users (name, timezone, telegram_chat_id) VALUES (:name,:tz,:chat) "
                                   "RETURNING id, name, timezone, telegram_chat_id, created_at"),
                              {"name": body.name, "tz": body.timezone, "chat": body.telegram_chat_id})).mappings().one()
    return dict(row)


@router.get("/users/{uid}")
async def get_user(uid: UUID = Depends(auth), conn=Depends(get_conn)):
    return await _user(conn, uid)


@router.patch("/users/{uid}")
async def patch_user(body: UserPatch, uid: UUID = Depends(auth), conn=Depends(get_conn)):
    await _user(conn, uid)
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise Problem(422, "Validation failed", "Provide at least one field to change.")
    sets = ", ".join(f"{k}=:{k}" for k in changes)
    row = (await conn.execute(text(f"UPDATE users SET {sets} WHERE id=:id "
                                   "RETURNING id, name, timezone, telegram_chat_id, created_at"),
                              {**changes, "id": uid})).mappings().one()
    if "timezone" in changes:
        # fire times are stored in UTC, so a timezone change must recompute them
        await _recompute_user_reminders(conn, uid, changes["timezone"])
    return dict(row)


async def _recompute_user_reminders(conn, uid: UUID, tz: str) -> None:
    rows = (await conn.execute(text("SELECT id, due_day, remind_days_before, remind_time FROM reminders "
                                    "WHERE user_id=:u AND deleted_at IS NULL"), {"u": uid})).mappings().all()
    for r in rows:
        fire, cycle = next_fire_at(r["due_day"], r["remind_days_before"], r["remind_time"], tz, _now())
        await conn.execute(text("UPDATE reminders SET next_fire_at=:f, next_cycle=:c, version=version+1, updated_at=now() "
                                "WHERE id=:id"), {"f": fire, "c": cycle, "id": r["id"]})


@router.delete("/users/{uid}", status_code=204)
async def delete_user(uid: UUID = Depends(auth), conn=Depends(get_conn)):
    await _user(conn, uid)
    await conn.execute(text("UPDATE users SET deleted_at=now() WHERE id=:id"), {"id": uid})
    # stop all their reminders too, otherwise the scheduler keeps firing for a deleted user
    await conn.execute(text("UPDATE reminders SET deleted_at=now() WHERE user_id=:id AND deleted_at IS NULL"), {"id": uid})
    return Response(status_code=204)


# ---------- reminders ----------
@router.post("/users/{uid}/reminders", status_code=201)
async def create_reminder(body: ReminderIn, response: Response, uid: UUID = Depends(auth), conn=Depends(get_conn),
                          idempotency_key: str | None = Header(default=None, max_length=100)):
    user = await _user(conn, uid)
    fire, cycle = next_fire_at(body.due_day, body.remind_days_before, body.remind_time, user["timezone"], _now())
    params = {**body.model_dump(), "category": body.category.value, "uid": uid, "fire": fire, "cycle": cycle,
              "idem": idempotency_key}
    try:
        row = (await conn.execute(text(
            "INSERT INTO reminders (user_id, category, payee_name, amount, currency, due_day, remind_days_before, "
            "remind_time, next_fire_at, next_cycle, idempotency_key) VALUES (:uid,:category,:payee_name,:amount,"
            ":currency,:due_day,:remind_days_before,:remind_time,:fire,:cycle,:idem) "
            f"RETURNING {REMINDER_COLS}"), params)).mappings().one()
    except IntegrityError:
        if not idempotency_key:
            raise
        # same key seen before: the client is retrying, so return the original instead of a duplicate
        row = (await conn.execute(text(f"SELECT {REMINDER_COLS} FROM reminders WHERE user_id=:u AND idempotency_key=:k"),
                                  {"u": uid, "k": idempotency_key})).mappings().one()
        response.status_code = 200
    return dict(row)


@router.get("/users/{uid}/reminders")
async def list_reminders(uid: UUID = Depends(auth), conn=Depends(get_conn), category: Category | None = None,
                         limit: int = Query(20, ge=1, le=100), cursor: str | None = None):
    # keyset pagination: stays O(log n) on page 10,000, unlike OFFSET
    where, params = "user_id=:u AND deleted_at IS NULL", {"u": uid, "lim": limit + 1}
    if category:
        where += " AND category=:cat"
        params["cat"] = category.value
    if cursor:
        try:
            ts, cid = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
            params["ts"], params["cid"] = datetime.fromisoformat(ts), UUID(cid)
        except Exception:
            raise Problem(422, "Validation failed", "Invalid cursor.")
        where += " AND (created_at, id) > (:ts, :cid)"
    rows = (await conn.execute(text(f"SELECT {REMINDER_COLS} FROM reminders WHERE {where} "
                                    "ORDER BY created_at, id LIMIT :lim"), params)).mappings().all()
    items = [dict(r) for r in rows[:limit]]
    nxt = None
    if len(rows) > limit:
        last = items[-1]
        nxt = base64.urlsafe_b64encode(f"{last['created_at'].isoformat()}|{last['id']}".encode()).decode()
    return {"items": items, "next_cursor": nxt}


@router.get("/reminders/{rid}")
async def get_reminder(rid: UUID, conn=Depends(get_conn), x_user_id: UUID | None = Header(default=None)):
    return await _reminder_for_user(conn, rid, x_user_id)


@router.patch("/reminders/{rid}")
async def patch_reminder(rid: UUID, body: ReminderPatch, conn=Depends(get_conn),
                         x_user_id: UUID | None = Header(default=None), if_match: int | None = Header(default=None)):
    cur = await _reminder_for_user(conn, rid, x_user_id)
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise Problem(422, "Validation failed", "Provide at least one field to change.")
    if "category" in changes:
        changes["category"] = changes["category"].value
    if any(v is None for v in changes.values()):
        raise Problem(422, "Validation failed", "Fields cannot be set to null.")
    if {"due_day", "remind_days_before", "remind_time"} & changes.keys():
        merged = {**cur, **changes}
        tz = (await _user(conn, cur["user_id"]))["timezone"]
        changes["next_fire_at"], changes["next_cycle"] = next_fire_at(
            merged["due_day"], merged["remind_days_before"], merged["remind_time"], tz, _now())
    sets = ", ".join(f"{k}=:{k}" for k in changes)
    # optimistic lock: the UPDATE only lands if nobody changed the row since the client read it
    guard = " AND version=:expected" if if_match is not None else ""
    row = (await conn.execute(text(f"UPDATE reminders SET {sets}, version=version+1, updated_at=now() "
                                   f"WHERE id=:id AND deleted_at IS NULL{guard} RETURNING {REMINDER_COLS}"),
                              {**changes, "id": rid, "expected": if_match})).mappings().first()
    if not row:
        raise Problem(409, "Version conflict", "The reminder changed since you read it. Re-fetch and retry.")
    return dict(row)


@router.delete("/reminders/{rid}", status_code=204)
async def delete_reminder(rid: UUID, conn=Depends(get_conn), x_user_id: UUID | None = Header(default=None)):
    await _reminder_for_user(conn, rid, x_user_id)
    await conn.execute(text("UPDATE reminders SET deleted_at=now(), updated_at=now() WHERE id=:id"), {"id": rid})
    return Response(status_code=204)


@router.post("/reminders/{rid}/pause")
async def pause(rid: UUID, conn=Depends(get_conn), x_user_id: UUID | None = Header(default=None)):
    await _reminder_for_user(conn, rid, x_user_id)
    row = (await conn.execute(text(f"UPDATE reminders SET active=false, version=version+1, updated_at=now() "
                                   f"WHERE id=:id RETURNING {REMINDER_COLS}"), {"id": rid})).mappings().one()
    return dict(row)


@router.post("/reminders/{rid}/resume")
async def resume(rid: UUID, conn=Depends(get_conn), x_user_id: UUID | None = Header(default=None)):
    cur = await _reminder_for_user(conn, rid, x_user_id)
    tz = (await _user(conn, cur["user_id"]))["timezone"]
    # recompute from now so a long pause doesn't fire a burst of stale reminders
    fire, cycle = next_fire_at(cur["due_day"], cur["remind_days_before"], cur["remind_time"], tz, _now())
    row = (await conn.execute(text("UPDATE reminders SET active=true, next_fire_at=:f, next_cycle=:c, version=version+1, "
                                   f"updated_at=now() WHERE id=:id RETURNING {REMINDER_COLS}"),
                              {"f": fire, "c": cycle, "id": rid})).mappings().one()
    return dict(row)


# ---------- payments & delivery history ----------
@router.post("/reminders/{rid}/payments", status_code=201)
async def mark_paid(rid: UUID, body: PaymentIn, conn=Depends(get_conn), x_user_id: UUID | None = Header(default=None)):
    cur = await _reminder_for_user(conn, rid, x_user_id)
    if body.cycle != due_date_for(body.cycle.year, body.cycle.month, cur["due_day"]):
        raise Problem(422, "Validation failed", f"cycle must be a due date of this reminder (day {cur['due_day']} of a month).")
    try:
        row = (await conn.execute(text("INSERT INTO payments (reminder_id, cycle, amount) VALUES (:r,:c,:a) "
                                       "RETURNING id, reminder_id, cycle, amount, paid_at"),
                                  {"r": rid, "c": body.cycle, "a": body.amount or cur["amount"]})).mappings().one()
    except IntegrityError:
        raise Problem(409, "Already paid", f"Cycle {body.cycle} is already marked paid.")
    return dict(row)


@router.get("/reminders/{rid}/notifications")
async def notifications(rid: UUID, conn=Depends(get_conn), x_user_id: UUID | None = Header(default=None)):
    await _reminder_for_user(conn, rid, x_user_id)
    rows = (await conn.execute(text("SELECT id, cycle, status, attempts, last_error, created_at, sent_at FROM notifications "
                                    "WHERE reminder_id=:r ORDER BY cycle DESC LIMIT 50"), {"r": rid})).mappings().all()
    return {"items": [dict(r) for r in rows]}
