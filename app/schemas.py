from datetime import date, time
from decimal import Decimal
from enum import Enum
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class Category(str, Enum):
    cook = "cook"
    cleaner = "cleaner"
    driver = "driver"
    dog_walker = "dog_walker"
    rent = "rent"
    electricity = "electricity"
    other = "other"


def _check_tz(v: str | None) -> str | None:
    if v is None:
        return v
    try:
        ZoneInfo(v)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError("must be an IANA timezone like Asia/Kolkata")
    return v


# Postgres bigint range; anything larger would be a 500 from the database instead of a 422
ChatId = Annotated[int, Field(ge=-(2**63), le=2**63 - 1)]


class UserIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    timezone: str = "Asia/Kolkata"
    telegram_chat_id: ChatId | None = None
    _tz = field_validator("timezone")(_check_tz)


class UserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    timezone: str | None = None
    telegram_chat_id: ChatId | None = None
    _tz = field_validator("timezone")(_check_tz)


Amount = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


class ReminderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Category
    payee_name: Name
    amount: Amount
    currency: Currency = "INR"
    due_day: int = Field(ge=1, le=31)
    remind_days_before: int = Field(default=1, ge=0, le=7)
    remind_time: time = time(9, 0)


class ReminderPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Category | None = None
    payee_name: Name | None = None
    amount: Amount | None = None
    currency: Currency | None = None
    due_day: int | None = Field(default=None, ge=1, le=31)
    remind_days_before: int | None = Field(default=None, ge=0, le=7)
    remind_time: time | None = None


class PaymentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cycle: date  # the due date of the cycle being paid, YYYY-MM-DD (see GET reminder -> next_cycle)
    amount: Amount | None = None
