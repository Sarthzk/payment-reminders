import os

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+asyncpg://reminders:reminders@localhost:5432/reminders")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
RATE_LIMIT_PER_MIN = int(os.getenv("RATE_LIMIT_PER_MIN", "120"))
