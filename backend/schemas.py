from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Generic, Literal, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_serializer, field_validator, model_validator

ItemT = TypeVar("ItemT")
_MONEY_STR_RE = re.compile(r"^(?:0|[1-9]\d*)(?:\.\d+)?$")
_SENSITIVE_KEYS = {"password", "current_password", "new_password", "refresh_token", "access_token", "token"}


def _parse_money_string(raw: object, field_name: str, *, allow_zero: bool = False) -> Decimal:
    if not isinstance(raw, str):
        raise ValueError(f"{field_name} must be provided as a decimal string")
    text = raw.strip()
    if not _MONEY_STR_RE.match(text):
        raise ValueError(f"{field_name} must be a valid decimal string")
    parts = text.split(".", 1)
    if len(parts) == 2 and len(parts[1]) > 2:
        raise ValueError(f"{field_name} cannot have more than 2 decimal places")
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{field_name} is not a valid decimal number") from exc
    if not amount.is_finite():
        raise ValueError(f"{field_name} must be finite")
    if allow_zero:
        if amount < Decimal("0"):
            raise ValueError(f"{field_name} cannot be negative")
    elif amount <= Decimal("0"):
        raise ValueError(f"{field_name} must be greater than zero")
    if abs(amount) >= Decimal("1000000000000"):
        raise ValueError(f"{field_name} exceeds allowed range")
    return amount


def _format_two_decimals(value: Decimal | str) -> str:
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    return f"{dec.quantize(Decimal('0.01')):.2f}"


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class OutputModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page(BaseModel, Generic[ItemT]):
    items: list[ItemT]
    total: int = Field(ge=0)


class RegisterInput(StrictInput):
    full_name: str = Field(min_length=1, max_length=80)
    email: EmailStr = Field(max_length=254)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("full_name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("full_name cannot be blank")
        return cleaned

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()


class LoginInput(StrictInput):
    email: EmailStr = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()


class RefreshInput(StrictInput):
    refresh_token: str = Field(min_length=1)


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class PasswordInput(StrictInput):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class ProfileInput(StrictInput):
    full_name: str = Field(min_length=1, max_length=80)
    reminders_enabled: bool

    @field_validator("full_name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("full_name cannot be blank")
        return cleaned


class ProfileOutput(OutputModel):
    id: int
    email: EmailStr
    full_name: str
    reminders_enabled: bool


class CategoryInput(StrictInput):
    name: str = Field(min_length=1, max_length=40)
    kind: Literal["income", "expense"]

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("name cannot be blank")
        return cleaned


class CategoryOutput(OutputModel):
    id: int
    name: str
    kind: Literal["income", "expense"]
    is_archived: bool = False


class TransactionInput(StrictInput):
    category_id: int = Field(gt=0)
    amount: str
    kind: Literal["income", "expense"]
    occurred_on: date
    notes: str | None = Field(default=None, max_length=250)

    @field_validator("amount")
    @classmethod
    def validate_amount(cls, v: object) -> Decimal:
        return _parse_money_string(v, "amount", allow_zero=False)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class TransactionOutput(OutputModel):
    id: int
    category_id: int
    amount: Decimal
    kind: Literal["income", "expense"]
    occurred_on: date
    notes: str | None = None

    @field_serializer("amount")
    def serialize_amount(self, value: Decimal) -> str:
        return _format_two_decimals(value)


class BudgetInput(StrictInput):
    category_id: int = Field(gt=0)
    month_start: date
    limit_amount: str

    @field_validator("month_start")
    @classmethod
    def validate_month_start(cls, v: date) -> date:
        if v.day != 1:
            raise ValueError("month_start must be the first day of the month")
        return v

    @field_validator("limit_amount")
    @classmethod
    def validate_limit_amount(cls, v: object) -> Decimal:
        return _parse_money_string(v, "limit_amount", allow_zero=False)


class BudgetOutput(OutputModel):
    id: int
    category_id: int
    month_start: date
    limit_amount: Decimal

    @field_serializer("limit_amount")
    def serialize_limit_amount(self, value: Decimal) -> str:
        return _format_two_decimals(value)


class ReminderInput(StrictInput):
    title: str = Field(min_length=1, max_length=120)
    schedule_type: Literal["once", "monthly"]
    scheduled_at: datetime
    timezone: str = Field(min_length=1, max_length=64)
    amount: str | None = None

    @field_validator("title")
    @classmethod
    def clean_title(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("title cannot be blank")
        return cleaned

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, v: str) -> str:
        tz_name = v.strip()
        try:
            ZoneInfo(tz_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("Invalid IANA timezone") from exc
        return tz_name

    @field_validator("scheduled_at")
    @classmethod
    def validate_scheduled_at(cls, v: datetime) -> datetime:
        if v.tzinfo is None or v.tzinfo.utcoffset(v) is None:
            raise ValueError("scheduled_at must include a timezone offset")
        return v

    @field_validator("amount")
    @classmethod
    def validate_optional_amount(cls, v: object) -> Decimal | None:
        if v is None:
            return None
        return _parse_money_string(v, "amount", allow_zero=True)

    @model_validator(mode="after")
    def validate_reminder_rules(self) -> "ReminderInput":
        ZoneInfo(self.timezone)
        return self


class ReminderOutput(OutputModel):
    id: int
    title: str
    schedule_type: Literal["once", "monthly"]
    scheduled_at: datetime
    timezone: str
    amount: Decimal | None = None

    @field_serializer("amount")
    def serialize_optional_amount(self, value: Decimal | None) -> str | None:
        if value is None:
            return None
        return _format_two_decimals(value)


class TemplateInput(StrictInput):
    name: str = Field(min_length=1, max_length=60)
    category_id: int = Field(gt=0)
    amount: str
    kind: Literal["income", "expense"]
    notes: str | None = Field(default=None, max_length=250)

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("name cannot be blank")
        return cleaned

    @field_validator("amount")
    @classmethod
    def validate_amount(cls, v: object) -> Decimal:
        return _parse_money_string(v, "amount", allow_zero=False)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class TemplateOutput(OutputModel):
    id: int
    name: str
    category_id: int
    amount: Decimal
    kind: Literal["income", "expense"]
    notes: str | None = None

    @field_serializer("amount")
    def serialize_amount(self, value: Decimal) -> str:
        return _format_two_decimals(value)