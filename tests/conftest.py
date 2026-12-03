import httpx
import pytest
from sqlalchemy import text

from app.db import engine, init_schema
from app.main import app


@pytest.fixture(autouse=True)
async def clean_db():
    await init_schema()
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE payments, notifications, reminders, users CASCADE"))
    yield


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
async def user(client):
    r = await client.post("/v1/users", json={"name": "Asha", "timezone": "Asia/Kolkata", "telegram_chat_id": 42})
    assert r.status_code == 201
    return r.json()


REMINDER = {"category": "cook", "payee_name": "Lakshmi", "amount": "12000.00", "due_day": 5}


@pytest.fixture
def hdr(user):
    return {"X-User-Id": user["id"]}
