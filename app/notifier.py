"""Delivery channel behind one interface. Swap Telegram for FCM/SMS/WhatsApp without touching scheduling."""
import logging
from typing import Protocol

import httpx

log = logging.getLogger("notifier")


class PermanentError(Exception):
    """Retrying will never help (bot blocked, chat not found)."""


class TransientError(Exception):
    """Provider hiccup (5xx, timeout): retry with backoff."""


class RateLimited(Exception):
    def __init__(self, retry_after: int):
        super().__init__(f"rate limited, retry in {retry_after}s")
        self.retry_after = retry_after


class Notifier(Protocol):
    async def send(self, chat_id: int, text: str) -> None: ...


class LogNotifier:
    """Used when no bot token is configured, and in tests."""
    def __init__(self):
        self.sent: list[tuple[int, str]] = []

    async def send(self, chat_id: int, text: str) -> None:
        self.sent.append((chat_id, text))
        log.info("[log-notifier] -> %s: %s", chat_id, text)


class TelegramNotifier:
    def __init__(self, token: str):
        self._url = f"https://api.telegram.org/bot{token}/sendMessage"
        self._http = httpx.AsyncClient(timeout=10)

    async def send(self, chat_id: int, text: str) -> None:
        try:
            r = await self._http.post(self._url, json={"chat_id": chat_id, "text": text})
        except httpx.HTTPError as e:
            raise TransientError(f"network: {e.__class__.__name__}") from e
        if r.status_code == 200:
            return
        if r.status_code == 429:
            raise RateLimited(int(r.json().get("parameters", {}).get("retry_after", 1)))
        if 400 <= r.status_code < 500:
            raise PermanentError(f"telegram {r.status_code}: {r.text[:200]}")
        raise TransientError(f"telegram {r.status_code}")
