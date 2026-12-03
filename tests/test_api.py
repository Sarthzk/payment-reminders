from tests.conftest import REMINDER


async def test_create_and_get_reminder(client, user, hdr):
    r = await client.post(f"/v1/users/{user['id']}/reminders", json=REMINDER, headers=hdr)
    assert r.status_code == 201
    body = r.json()
    assert body["next_fire_at"] and body["version"] == 1
    g = await client.get(f"/v1/reminders/{body['id']}", headers=hdr)
    assert g.status_code == 200 and g.json()["payee_name"] == "Lakshmi"


async def test_validation_returns_problem_json(client, user, hdr):
    bad = {**REMINDER, "due_day": 32, "amount": "-5", "category": "chef"}
    r = await client.post(f"/v1/users/{user['id']}/reminders", json=bad, headers=hdr)
    assert r.status_code == 422
    assert r.headers["content-type"].startswith("application/problem+json")
    fields = {e["field"] for e in r.json()["errors"]}
    assert {"due_day", "amount", "category"} <= fields


async def test_bad_timezone_rejected(client):
    r = await client.post("/v1/users", json={"name": "X", "timezone": "Mars/Olympus"})
    assert r.status_code == 422


async def test_auth_required_and_isolated(client, user, hdr):
    assert (await client.post(f"/v1/users/{user['id']}/reminders", json=REMINDER)).status_code == 401
    other = (await client.post("/v1/users", json={"name": "Other"})).json()
    r = await client.post(f"/v1/users/{user['id']}/reminders", json=REMINDER, headers={"X-User-Id": other["id"]})
    assert r.status_code == 403
    rid = (await client.post(f"/v1/users/{user['id']}/reminders", json=REMINDER, headers=hdr)).json()["id"]
    assert (await client.get(f"/v1/reminders/{rid}", headers={"X-User-Id": other["id"]})).status_code == 404


async def test_not_found(client, hdr):
    r = await client.get("/v1/reminders/00000000-0000-0000-0000-000000000000", headers=hdr)
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/problem+json")


async def test_patch_recomputes_schedule_and_locks(client, user, hdr):
    c = (await client.post(f"/v1/users/{user['id']}/reminders", json=REMINDER, headers=hdr)).json()
    p = await client.patch(f"/v1/reminders/{c['id']}", json={"due_day": 20}, headers={**hdr, "If-Match": "1"})
    assert p.status_code == 200 and p.json()["version"] == 2
    assert p.json()["next_cycle"] != c["next_cycle"]
    stale = await client.patch(f"/v1/reminders/{c['id']}", json={"amount": "1.00"}, headers={**hdr, "If-Match": "1"})
    assert stale.status_code == 409


async def test_soft_delete_hides_reminder(client, user, hdr):
    rid = (await client.post(f"/v1/users/{user['id']}/reminders", json=REMINDER, headers=hdr)).json()["id"]
    assert (await client.delete(f"/v1/reminders/{rid}", headers=hdr)).status_code == 204
    assert (await client.get(f"/v1/reminders/{rid}", headers=hdr)).status_code == 404


async def test_idempotency_key_dedupes_create(client, user, hdr):
    h = {**hdr, "Idempotency-Key": "abc"}
    a = await client.post(f"/v1/users/{user['id']}/reminders", json=REMINDER, headers=h)
    b = await client.post(f"/v1/users/{user['id']}/reminders", json=REMINDER, headers=h)
    assert a.status_code == 201 and b.status_code == 200 and a.json()["id"] == b.json()["id"]


async def test_pagination_with_cursor_and_filter(client, user, hdr):
    for i in range(5):
        cat = "rent" if i == 0 else "cook"
        await client.post(f"/v1/users/{user['id']}/reminders", json={**REMINDER, "category": cat}, headers=hdr)
    seen, cursor = [], None
    while True:
        url = f"/v1/users/{user['id']}/reminders?limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = (await client.get(url, headers=hdr)).json()
        seen += [i["id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 5 and len(set(seen)) == 5
    only_rent = (await client.get(f"/v1/users/{user['id']}/reminders?category=rent", headers=hdr)).json()
    assert len(only_rent["items"]) == 1


async def test_mark_paid_twice_is_409(client, user, hdr):
    c = (await client.post(f"/v1/users/{user['id']}/reminders", json=REMINDER, headers=hdr)).json()
    body = {"cycle": c["next_cycle"]}
    assert (await client.post(f"/v1/reminders/{c['id']}/payments", json=body, headers=hdr)).status_code == 201
    assert (await client.post(f"/v1/reminders/{c['id']}/payments", json=body, headers=hdr)).status_code == 409
    wrong = await client.post(f"/v1/reminders/{c['id']}/payments", json={"cycle": "2026-12-09"}, headers=hdr)
    assert wrong.status_code == 422  # due_day is 5, so the 9th is not a cycle


async def test_pause_resume(client, user, hdr):
    c = (await client.post(f"/v1/users/{user['id']}/reminders", json=REMINDER, headers=hdr)).json()
    assert (await client.post(f"/v1/reminders/{c['id']}/pause", headers=hdr)).json()["active"] is False
    assert (await client.post(f"/v1/reminders/{c['id']}/resume", headers=hdr)).json()["active"] is True


async def test_delete_user_stops_reminders(client, user, hdr):
    rid = (await client.post(f"/v1/users/{user['id']}/reminders", json=REMINDER, headers=hdr)).json()["id"]
    assert (await client.delete(f"/v1/users/{user['id']}", headers=hdr)).status_code == 204
    assert (await client.get(f"/v1/users/{user['id']}", headers=hdr)).status_code == 404


async def test_huge_chat_id_is_422_not_500(client):
    r = await client.post("/v1/users", json={"name": "X", "telegram_chat_id": 10**30})
    assert r.status_code == 422
    u = (await client.post("/v1/users", json={"name": "Y"})).json()
    p = await client.patch(f"/v1/users/{u['id']}", json={"telegram_chat_id": 10**30}, headers={"X-User-Id": u["id"]})
    assert p.status_code == 422


async def test_rate_limit_cannot_be_dodged_with_fake_user_ids(client, monkeypatch):
    from app import config, main
    await main._redis.delete(*[k async for k in main._redis.scan_iter("rl:*")] or ["rl:none"])
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MIN", 3)
    codes = [(await client.get("/healthz", headers={"X-User-Id": f"00000000-0000-0000-0000-{i:012d}"})).status_code
             for i in range(5)]
    await main._redis.delete(*[k async for k in main._redis.scan_iter("rl:*")] or ["rl:none"])
    assert codes[:3] == [200, 200, 200] and codes[3:] == [429, 429]
