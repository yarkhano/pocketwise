"""Public request/response types.

Inputs forbid unknown keys. Money is a decimal string on the wire, calendar dates
are date-only strings, and instants are timestamps with an offset.
Nothing here exposes password hashes, user_id or session internals.
"""
import re
from collections.abc import Sequence
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Any, Generic, Literal, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    PlainSerializer,
    StrictBool,
    StrictInt,
    StringConstraints,
    WithJsonSchema,
    model_validator,
)

# --------------------------------------------------------------------------
# Constants shared with routers
# --------------------------------------------------------------------------
DEFAULT_PAGE_LIMIT = 200
MAX_PAGE_LIMIT = 200
MAX_MONEY = Decimal("999999999999.99")
MAX_COLOR_VALUE = 4294967295

_MONEY_RE = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,2})?")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


# --------------------------------------------------------------------------
# Field validators / reusable annotated types
# --------------------------------------------------------------------------
def _strip_text(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


def _text(max_length: int, min_length: int = 1):
    return Annotated[
        str,
        StringConstraints(min_length=min_length, max_length=max_length),
        BeforeValidator(_strip_text),
    ]


def _parse_money(value: Any) -> Decimal:
    if not isinstance(value, str):
        raise ValueError('amount must be a decimal string such as "350.50"')
    if not _MONEY_RE.fullmatch(value):
        raise ValueError(
            "amount must be a positive decimal string with at most 2 fractional digits"
        )
    amount = Decimal(value).quantize(Decimal("0.01"))
    if amount <= 0:
        raise ValueError("amount must be greater than zero")
    if amount > MAX_MONEY:
        raise ValueError("amount is too large")
    return amount


def _parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        raise ValueError("must be a calendar date (YYYY-MM-DD)")
    if isinstance(value, date):
        return value
    if isinstance(value, str) and _DATE_RE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ValueError("not a valid calendar date") from None
    raise ValueError("must be a calendar date (YYYY-MM-DD)")


def _require_first_day(value: date) -> date:
    if value.day != 1:
        raise ValueError("month_start must be the first day of a month")
    return value


def _parse_aware_datetime(value: Any) -> datetime:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("must be an ISO-8601 timestamp with a UTC offset") from None
    elif isinstance(value, datetime):
        parsed = value
    else:
        raise ValueError("must be an ISO-8601 timestamp with a UTC offset")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must include a UTC offset such as Z")
    return parsed.astimezone(timezone.utc)


def _parse_timezone(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("timezone must be an IANA zone name")
    name = value.strip()
    if not name or len(name) > 64:
        raise ValueError("timezone must be an IANA zone name of at most 64 characters")
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError("unknown timezone") from None
    return name


def _normalize_email(value: Any) -> Any:
    return value.strip().lower() if isinstance(value, str) else value


def _check_email(value: str) -> str:
    value = value.lower()
    if len(value) > 254:
        raise ValueError("email is too long")
    return value


def _money_out(value: Decimal) -> str:
    return f"{value:.2f}"


def _instant_out(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# Inputs
Money = Annotated[
    Decimal,
    BeforeValidator(_parse_money),
    WithJsonSchema({"type": "string", "examples": ["350.50"]}),
]
DateOnly = Annotated[
    date,
    BeforeValidator(_parse_date),
    WithJsonSchema({"type": "string", "format": "date", "examples": ["2026-11-01"]}),
]
MonthStart = Annotated[
    date,
    BeforeValidator(_parse_date),
    AfterValidator(_require_first_day),
    WithJsonSchema({"type": "string", "format": "date", "examples": ["2026-11-01"]}),
]
AwareDateTime = Annotated[
    datetime,
    BeforeValidator(_parse_aware_datetime),
    WithJsonSchema({"type": "string", "format": "date-time"}),
]
TimezoneName = Annotated[str, BeforeValidator(_parse_timezone)]
Email = Annotated[EmailStr, BeforeValidator(_normalize_email), AfterValidator(_check_email)]

FullName = _text(80)
CategoryName = _text(40)
IconKey = _text(40)
Note = _text(250, min_length=0)
ReminderTitle = _text(120)
TemplateName = _text(60)

NewPassword = Annotated[str, StringConstraints(min_length=8, max_length=128)]
LoginPassword = Annotated[str, StringConstraints(min_length=1, max_length=128)]
OpaqueToken = Annotated[str, StringConstraints(min_length=1, max_length=512)]

EntityId = Annotated[StrictInt, "positive database identifier"]

# Outputs
MoneyOut = Annotated[
    Decimal,
    PlainSerializer(_money_out, return_type=str),
    WithJsonSchema({"type": "string", "examples": ["350.50"]}),
]
InstantOut = Annotated[
    datetime,
    PlainSerializer(_instant_out, return_type=str),
    WithJsonSchema({"type": "string", "format": "date-time"}),
]

CategoryType = Literal["income", "expense"]
RepeatType = Literal["once", "monthly"]


# --------------------------------------------------------------------------
# Base classes
# --------------------------------------------------------------------------
class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class _Output(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --------------------------------------------------------------------------
# Identity / profile
# --------------------------------------------------------------------------
class RegisterInput(_Input):
    full_name: FullName
    email: Email
    password: NewPassword


class LoginInput(_Input):
    email: Email
    password: LoginPassword


class RefreshInput(_Input):
    refresh_token: OpaqueToken


class TokenPair(_Output):
    access_token: str
    refresh_token: str


class PasswordInput(_Input):
    current_password: LoginPassword
    new_password: NewPassword

    @model_validator(mode="after")
    def _must_differ(self) -> "PasswordInput":
        if self.current_password == self.new_password:
            raise ValueError("new password must differ from the current password")
        return self


class ProfileInput(_Input):
    full_name: FullName
    reminders_enabled: StrictBool


class ProfileOutput(_Output):
    id: int
    full_name: str
    email: str
    reminders_enabled: bool


# --------------------------------------------------------------------------
# Categories
# --------------------------------------------------------------------------
class CategoryInput(_Input):
    name: CategoryName
    type: CategoryType
    icon_key: IconKey
    color_value: Annotated[StrictInt, "unsigned 32-bit ARGB"]
    is_archived: StrictBool

    @model_validator(mode="after")
    def _color_range(self) -> "CategoryInput":
        if not 0 <= self.color_value <= MAX_COLOR_VALUE:
            raise ValueError("color_value must be an unsigned 32-bit integer")
        return self


class CategoryOutput(_Output):
    id: int
    name: str
    type: CategoryType
    icon_key: str
    color_value: int
    is_archived: bool


# --------------------------------------------------------------------------
# Transactions
# --------------------------------------------------------------------------
class TransactionInput(_Input):
    category_id: StrictInt
    amount: Money
    transaction_date: DateOnly
    note: Note = ""

    @model_validator(mode="after")
    def _ids(self) -> "TransactionInput":
        if self.category_id <= 0:
            raise ValueError("category_id must be a positive integer")
        return self


class TransactionOutput(_Output):
    id: int
    category_id: int
    amount: MoneyOut
    transaction_date: date
    note: str


# --------------------------------------------------------------------------
# Budgets
# --------------------------------------------------------------------------
class BudgetInput(_Input):
    category_id: StrictInt
    month_start: MonthStart
    limit_amount: Money

    @model_validator(mode="after")
    def _ids(self) -> "BudgetInput":
        if self.category_id <= 0:
            raise ValueError("category_id must be a positive integer")
        return self


class BudgetOutput(_Output):
    id: int
    category_id: int
    month_start: date
    limit_amount: MoneyOut


# --------------------------------------------------------------------------
# Reminders
# --------------------------------------------------------------------------
class ReminderInput(_Input):
    title: ReminderTitle
    scheduled_at: AwareDateTime
    timezone: TimezoneName
    repeat_type: RepeatType
    is_enabled: StrictBool


class ReminderOutput(_Output):
    id: int
    title: str
    scheduled_at: InstantOut
    timezone: str
    repeat_type: RepeatType
    is_enabled: bool


# --------------------------------------------------------------------------
# Templates
# --------------------------------------------------------------------------
class TemplateInput(_Input):
    category_id: StrictInt
    name: TemplateName
    amount: Money
    note: Note = ""

    @model_validator(mode="after")
    def _ids(self) -> "TemplateInput":
        if self.category_id <= 0:
            raise ValueError("category_id must be a positive integer")
        return self


class TemplateOutput(_Output):
    id: int
    category_id: int
    name: str
    amount: MoneyOut
    note: str


# --------------------------------------------------------------------------
# Paging
# --------------------------------------------------------------------------
T = TypeVar("T", bound=BaseModel)


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int


def make_page(output_model: type[T], rows: Sequence[Any], total: int) -> "Page[T]":
    """Build a typed Page from ORM rows. `total` is counted before paging."""
    return Page[output_model](  # type: ignore[valid-type]
        items=[output_model.model_validate(row) for row in rows],
        total=total,
    )