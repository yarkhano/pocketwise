"""Integration tests against an isolated PostgreSQL database.

Safety: the suite refuses to run unless TEST_DATABASE_URL (environment or
backend/.env) names a database that contains "test" and is different from the
project DATABASE_URL. The schema there is dropped and rebuilt from the real
Alembic migrations once per session, and all data is truncated before each test.

Run from backend:   .\\.venv\\Scripts\\python.exe -m pytest -q test_api.py
"""
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent


def _read_setting(name: str) -> str | None:
    value = os.environ.get(name)
    if value:
        return value
    env_file = BACKEND_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, raw = line.partition("=")
            if key.strip().upper() == name:
                return raw.strip().strip('"').strip("'")
    return None


def _guard_and_configure_environment() -> str:
    from sqlalchemy.engine import make_url

    test_url = _read_setting("TEST_DATABASE_URL")
    main_url = _read_setting("DATABASE_URL")
    if not test_url:
        pytest.exit("TEST_DATABASE_URL is not set: refusing to run tests.", returncode=2)
    test = make_url(test_url)
    if "test" not in (test.database or "").lower():
        pytest.exit("TEST_DATABASE_URL must name a database containing 'test'.", returncode=2)
    if main_url:
        main = make_url(main_url)
        if (main.database, main.host, main.port) == (test.database, test.host, test.port):
            pytest.exit("TEST_DATABASE_URL points at the project database.", returncode=2)

    os.environ["DATABASE_URL"] = test_url
    os.environ["APP_ENV"] = "test"
    os.environ["DEBUG"] = "false"
    os.environ["LOG_LEVEL"] = "INFO"
    os.environ["JWT_SECRET_KEY"] = "pytest-only-signing-key-0123456789abcdef-0123456789"
    os.environ["ACCESS_TOKEN_EXPIRE_MINUTES"] = "15"
    os.environ["REFRESH_TOKEN_EXPIRE_DAYS"] = "7"
    os.environ["CORS_ORIGINS"] = '["http://localhost:7357"]'
    os.environ["RATE_LIMIT_ATTEMPTS"] = "1000"
    os.environ["RATE_LIMIT_WINDOW_SECONDS"] = "60"
    return test_url


TEST_URL = _guard_and_configure_environment()

import jwt  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pwdlib import PasswordHash  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from sqlalchemy import create_engine, func, select, text, update  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import auth  # noqa: E402
from database import Settings, get_db, settings  # noqa: E402
from main import app  # noqa: E402
from models import (  # noqa: E402
    AuthSession,
    Budget,
    Category,
    Reminder,
    Template,
    Transaction,
    User,
)

V1 = "/api/v1"
PASSWORD = "VivaOnly-2468!"
ALL_TABLES = "auth_sessions, quick_templates, reminders, budgets, transactions, categories, users"


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------
@pytest.fixture(scope="session")
def test_engine():
    engine = create_engine(TEST_URL, pool_pre_ping=True)
    with engine.begin() as connection:
        connection.execute(text(f"DROP TABLE IF EXISTS {ALL_TABLES}, alembic_version CASCADE"))
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations").replace("%", "%%"))
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "head")
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def session_factory(test_engine):
    return sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)


@pytest.fixture(autouse=True)
def clean_database(test_engine):
    with test_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {ALL_TABLES} RESTART IDENTITY CASCADE"))
    auth.reset_rate_limits()
    yield


@pytest.fixture
def db_session(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture
def client(session_factory):
    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        # Context manager => lifespan startup/shutdown run.
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


@dataclass
class Account:
    email: str
    password: str
    id: int
    tokens: dict
    headers: dict
    cats: dict


def make_user(client, email: str, name: str = "Test User", password: str = PASSWORD) -> Account:
    response = client.post(
        f"{V1}/auth/register", json={"full_name": name, "email": email, "password": password}
    )
    assert response.status_code == 201, response.text
    response = client.post(f"{V1}/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    tokens = response.json()
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    me = client.get(f"{V1}/users/me", headers=headers).json()
    page = client.get(
        f"{V1}/categories",
        params={"limit": 200, "offset": 0, "include_archived": True},
        headers=headers,
    ).json()
    cats = {c["name"]: c["id"] for c in page["items"]}
    return Account(email, password, me["id"], tokens, headers, cats)


@pytest.fixture
def user_a(client):
    return make_user(client, "owner.a@example.org", "Owner A")


@pytest.fixture
def user_b(client):
    return make_user(client, "owner.b@example.org", "Owner B")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def items(client, path, headers, **params):
    query = {"limit": 200, "offset": 0, **params}
    response = client.get(f"{V1}{path}", params=query, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def create(client, account, path, body):
    response = client.post(f"{V1}{path}", json=body, headers=account.headers)
    assert response.status_code == 201, response.text
    assert response.content == b""
    extra = {"include_archived": True} if path == "/categories" else {}
    page = items(client, path, account.headers, **extra)
    return max(page["items"], key=lambda row: row["id"])


def count(db, model, **filters) -> int:
    return db.execute(select(func.count()).select_from(model).filter_by(**filters)).scalar_one()


def future_instant(days: int = 30) -> str:
    moment = (datetime.now(timezone.utc) + timedelta(days=days)).replace(microsecond=0)
    return moment.isoformat().replace("+00:00", "Z")


def category_body(**over):
    body = {
        "name": "Groceries",
        "type": "expense",
        "icon_key": "food",
        "color_value": 4293357312,
        "is_archived": False,
    }
    body.update(over)
    return body


def txn_body(category_id, **over):
    body = {
        "category_id": category_id,
        "amount": "350.50",
        "transaction_date": "2026-10-12",
        "note": "Lunch",
    }
    body.update(over)
    return body


def budget_body(category_id, **over):
    body = {"category_id": category_id, "month_start": "2026-10-01", "limit_amount": "10000.00"}
    body.update(over)
    return body


def template_body(category_id, **over):
    body = {"category_id": category_id, "name": "Lunch", "amount": "350.00", "note": "Lunch"}
    body.update(over)
    return body


def reminder_body(**over):
    body = {
        "title": "Internet bill",
        "scheduled_at": future_instant(),
        "timezone": "Asia/Karachi",
        "repeat_type": "once",
        "is_enabled": True,
    }
    body.update(over)
    return body


def set_archived(client, account, name, archived):
    page = items(client, "/categories", account.headers, include_archived=True)
    category = next(c for c in page["items"] if c["name"] == name)
    body = {k: category[k] for k in ("name", "type", "icon_key", "color_value")}
    body["is_archived"] = archived
    return client.patch(
        f"{V1}/categories/{category['id']}", json=body, headers=account.headers
    )


# --------------------------------------------------------------------------
# Contract / app wiring
# --------------------------------------------------------------------------
def test_openapi_has_26_business_operations(client):
    spec = client.get("/openapi.json").json()
    operations = [
        (method, path)
        for path, methods in spec["paths"].items()
        if path.startswith(V1)
        for method in methods
        if method in {"get", "post", "patch", "delete"}
    ]
    assert len(operations) == 26
    assert all(path.count("/api/v1") == 1 for _, path in operations)
    assert not any("/reports" in path for path in spec["paths"])
    assert not any(m == "delete" and p.startswith(f"{V1}/categories") for m, p in operations)


def test_lifespan_runs_readiness_check(caplog):
    with caplog.at_level(logging.INFO, logger="pocketwise"):
        with TestClient(app):
            pass
    assert "Database connection OK" in caplog.text


def test_cors_preflight_allows_only_configured_origin(client):
    request_headers = {
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type",
    }
    allowed = client.options(
        f"{V1}/transactions", headers={"Origin": "http://localhost:7357", **request_headers}
    )
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:7357"
    denied = client.options(
        f"{V1}/transactions", headers={"Origin": "http://evil.example", **request_headers}
    )
    assert "access-control-allow-origin" not in denied.headers


def test_settings_reject_weak_values():
    good = dict(
        database_url="postgresql+psycopg://u:s3cret-pw@localhost:5432/db",
        jwt_secret_key="k" * 40,
        _env_file=None,
    )
    Settings(**good)
    with pytest.raises(ValidationError):
        Settings(**{**good, "jwt_secret_key": "short"})
    with pytest.raises(ValidationError):
        Settings(**{**good, "jwt_secret_key": "change-me-" + "k" * 40})
    with pytest.raises(ValidationError):
        Settings(**{**good, "database_url": "postgresql+psycopg://u:change-me@localhost/db"})
    with pytest.raises(ValidationError):
        Settings(**{**good, "database_url": "postgresql://u:pw@localhost/db"})
    with pytest.raises(ValidationError):
        Settings(**{**good, "cors_origins": ["*"]})
    with pytest.raises(ValidationError):
        Settings(**{**good, "app_env": "production", "debug": True, "cors_origins": ["https://a.b"]})


PROTECTED = [
    ("GET", "/users/me"),
    ("PATCH", "/users/me"),
    ("POST", "/users/me/password"),
    ("GET", "/categories"),
    ("POST", "/categories"),
    ("PATCH", "/categories/1"),
    ("GET", "/transactions"),
    ("POST", "/transactions"),
    ("PATCH", "/transactions/1"),
    ("DELETE", "/transactions/1"),
    ("GET", "/budgets"),
    ("POST", "/budgets"),
    ("PATCH", "/budgets/1"),
    ("DELETE", "/budgets/1"),
    ("GET", "/reminders"),
    ("POST", "/reminders"),
    ("PATCH", "/reminders/1"),
    ("DELETE", "/reminders/1"),
    ("GET", "/templates"),
    ("POST", "/templates"),
    ("PATCH", "/templates/1"),
    ("DELETE", "/templates/1"),
]


@pytest.mark.parametrize("method,path", PROTECTED)
def test_protected_routes_require_bearer(client, method, path):
    response = client.request(method, f"{V1}{path}", json={})
    assert response.status_code == 401
    garbage = client.request(
        method, f"{V1}{path}", json={}, headers={"Authorization": "Bearer not-a-token"}
    )
    assert garbage.status_code == 401


# --------------------------------------------------------------------------
# Registration / login
# --------------------------------------------------------------------------
def test_register_creates_owner_and_default_categories(client, db_session):
    response = client.post(
        f"{V1}/auth/register",
        json={"full_name": "  Demo Student ", "email": "Student@Example.org", "password": PASSWORD},
    )
    assert response.status_code == 201
    assert response.content == b""
    user = db_session.execute(select(User)).scalar_one()
    assert user.email == "student@example.org"
    assert user.full_name == "Demo Student"
    assert user.reminders_enabled is False
    assert count(db_session, Category, user_id=user.id) == 6


def test_default_categories_wire_format(client, user_a):
    page = items(client, "/categories", user_a.headers)
    assert page["total"] == 6
    assert set(page["items"][0]) == {"id", "name", "type", "icon_key", "color_value", "is_archived"}
    by_name = {c["name"]: c for c in page["items"]}
    assert by_name["Food"]["color_value"] == 4293357312
    assert by_name["Shopping"]["color_value"] == 4287837162
    assert by_name["Salary"]["type"] == "income"
    assert all(isinstance(c["color_value"], int) for c in page["items"])


def test_duplicate_email_conflicts_and_leaves_one_owner(client, db_session):
    first = client.post(
        f"{V1}/auth/register",
        json={"full_name": "A", "email": "dup@example.org", "password": PASSWORD},
    )
    second = client.post(
        f"{V1}/auth/register",
        json={"full_name": "B", "email": "DUP@Example.org", "password": PASSWORD},
    )
    assert (first.status_code, second.status_code) == (201, 409)
    assert count(db_session, User) == 1
    assert count(db_session, Category) == 6


def test_registration_rolls_back_when_defaults_fail(client, db_session, monkeypatch):
    monkeypatch.setattr(
        auth,
        "DEFAULT_CATEGORIES",
        (("Food", "expense", "food", 1), ("FOOD", "expense", "food", 2)),
    )
    response = client.post(
        f"{V1}/auth/register",
        json={"full_name": "A", "email": "rollback@example.org", "password": PASSWORD},
    )
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error."}
    assert "constraint" not in response.text.lower()
    assert count(db_session, User) == 0
    assert count(db_session, Category) == 0


@pytest.mark.parametrize(
    "body",
    [
        {"full_name": "A", "email": "not-an-email", "password": "pw-Zq7-long"},
        {"full_name": "", "email": "a@example.org", "password": "pw-Zq7-long"},
        {"full_name": "x" * 81, "email": "a@example.org", "password": "pw-Zq7-long"},
        {"full_name": "A", "email": "a@example.org", "password": "x" * 129},
        {"full_name": "A", "email": "a@example.org"},
        {"full_name": "A", "email": "a@example.org", "password": "pw-Zq7-long", "user_id": 1},
    ],
)
def test_register_validation_422(client, body):
    assert client.post(f"{V1}/auth/register", json=body).status_code == 422


def test_validation_errors_do_not_echo_secrets(client):
    secret = "pw-Zq7"  # too short on purpose
    response = client.post(
        f"{V1}/auth/register",
        json={"full_name": "A", "email": "a@example.org", "password": secret},
    )
    assert response.status_code == 422
    assert secret not in response.text
    for entry in response.json()["detail"]:
        assert set(entry) <= {"loc", "msg", "type"}


def test_login_success_and_failures(client, user_a):
    ok = client.post(f"{V1}/auth/login", json={"email": "OWNER.A@example.org", "password": PASSWORD})
    assert ok.status_code == 200
    body = ok.json()
    assert set(body) == {"access_token", "refresh_token"}
    assert all(isinstance(v, str) and v for v in body.values())

    wrong = client.post(f"{V1}/auth/login", json={"email": user_a.email, "password": PASSWORD + "x"})
    unknown = client.post(f"{V1}/auth/login", json={"email": "nobody@example.org", "password": PASSWORD})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()

    form = client.post(
        f"{V1}/auth/login", data={"username": user_a.email, "password": PASSWORD}
    )
    assert form.status_code == 422


def test_password_hashes_are_salted_argon2_and_never_returned(client, db_session):
    a = make_user(client, "salt.a@example.org")
    make_user(client, "salt.b@example.org")
    hashes = [row for row in db_session.execute(select(User.password_hash)).scalars()]
    assert len(set(hashes)) == 2
    hasher = PasswordHash.recommended()
    assert all(h.startswith("$argon2") and hasher.verify(PASSWORD, h) for h in hashes)
    me = client.get(f"{V1}/users/me", headers=a.headers)
    assert "password" not in me.text and "$argon2" not in me.text


def test_login_rate_limit_returns_429(client, user_a, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_attempts", 3)
    auth.reset_rate_limits()
    body = {"email": user_a.email, "password": "Wrong-Pass-123!"}
    codes = [client.post(f"{V1}/auth/login", json=body).status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]
    blocked = client.post(f"{V1}/auth/login", json=body)
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1


def test_logs_contain_no_credentials(client, user_a, caplog):
    with caplog.at_level(logging.INFO):
        client.post(f"{V1}/auth/login", json={"email": user_a.email, "password": "Wrong-Pass-123!"})
        client.get(f"{V1}/users/me", headers=user_a.headers)
    assert "Wrong-Pass-123!" not in caplog.text
    assert user_a.tokens["access_token"] not in caplog.text
    assert user_a.tokens["refresh_token"] not in caplog.text
    assert "-> 401" in caplog.text


# --------------------------------------------------------------------------
# Tokens, sessions, profile
# --------------------------------------------------------------------------
def test_profile_read_and_update(client, user_a):
    me = client.get(f"{V1}/users/me", headers=user_a.headers)
    assert me.status_code == 200
    assert me.json() == {
        "id": user_a.id,
        "full_name": "Owner A",
        "email": "owner.a@example.org",
        "reminders_enabled": False,
    }
    update_response = client.patch(
        f"{V1}/users/me",
        json={"full_name": "  New Name ", "reminders_enabled": True},
        headers=user_a.headers,
    )
    assert update_response.status_code == 204 and update_response.content == b""
    after = client.get(f"{V1}/users/me", headers=user_a.headers).json()
    assert after["full_name"] == "New Name"
    assert after["reminders_enabled"] is True
    assert after["email"] == "owner.a@example.org"


@pytest.mark.parametrize(
    "body",
    [
        {"full_name": "", "reminders_enabled": False},
        {"full_name": "A", "reminders_enabled": "true"},
        {"full_name": "A"},
        {"full_name": "A", "reminders_enabled": False, "user_id": 2},
        {"full_name": "A", "reminders_enabled": False, "email": "x@example.org"},
    ],
)
def test_profile_update_validation(client, user_a, body):
    assert client.patch(f"{V1}/users/me", json=body, headers=user_a.headers).status_code == 422


def test_refresh_rotates_and_old_token_fails_on_replay(client, user_a):
    old_refresh = user_a.tokens["refresh_token"]
    rotated = client.post(f"{V1}/auth/refresh", json={"refresh_token": old_refresh})
    assert rotated.status_code == 200
    pair = rotated.json()
    assert pair["refresh_token"] != old_refresh
    assert client.post(f"{V1}/auth/refresh", json={"refresh_token": old_refresh}).status_code == 401
    me = client.get(f"{V1}/users/me", headers={"Authorization": f"Bearer {pair['access_token']}"})
    assert me.status_code == 200
    again = client.post(f"{V1}/auth/refresh", json={"refresh_token": pair["refresh_token"]})
    assert again.status_code == 200


def test_concurrent_refresh_only_one_wins(client, user_a):
    token = user_a.tokens["refresh_token"]

    def call(_):
        return client.post(f"{V1}/auth/refresh", json={"refresh_token": token}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(pool.map(call, range(2)))
    assert statuses == [200, 401]


def test_logout_revokes_session_and_is_idempotent(client, user_a):
    refresh = user_a.tokens["refresh_token"]
    first = client.post(f"{V1}/auth/logout", json={"refresh_token": refresh})
    assert first.status_code == 204 and first.content == b""
    assert client.get(f"{V1}/users/me", headers=user_a.headers).status_code == 401
    assert client.post(f"{V1}/auth/refresh", json={"refresh_token": refresh}).status_code == 401
    assert client.post(f"{V1}/auth/logout", json={"refresh_token": refresh}).status_code == 204
    assert client.post(f"{V1}/auth/logout", json={"refresh_token": "never-issued-token"}).status_code == 204
    assert client.post(f"{V1}/auth/logout", json={}).status_code == 422


def test_forged_and_invalid_access_tokens_rejected(client, user_a):
    claims = jwt.decode(
        user_a.tokens["access_token"], settings.jwt_secret_key, algorithms=["HS256"]
    )
    now = int(time.time())

    def me(token):
        return client.get(f"{V1}/users/me", headers={"Authorization": f"Bearer {token}"}).status_code

    key = settings.jwt_secret_key
    assert me(jwt.encode({**claims}, key, algorithm="HS256")) == 200
    assert me(jwt.encode({**claims, "iat": now - 900, "exp": now - 10}, key, algorithm="HS256")) == 401
    assert me(jwt.encode({**claims, "typ": "refresh"}, key, algorithm="HS256")) == 401
    assert me(jwt.encode({**claims}, "another-secret-key-0123456789abcdef-0123", algorithm="HS256")) == 401
    assert me(jwt.encode({**claims}, key, algorithm="HS512")) == 401
    assert me(jwt.encode({**claims}, "", algorithm="none")) == 401
    assert me(jwt.encode({**claims, "sid": 999999}, key, algorithm="HS256")) == 401
    assert me(jwt.encode({**claims, "sub": str(user_a.id + 1)}, key, algorithm="HS256")) == 401
    assert me(jwt.encode({**claims, "sub": user_a.id}, key, algorithm="HS256")) == 401  # int sub


def test_expired_session_blocks_access_and_refresh(client, user_a, db_session):
    db_session.execute(
        update(AuthSession).values(expires_at=datetime.now(timezone.utc) - timedelta(hours=1))
    )
    db_session.commit()
    assert client.get(f"{V1}/users/me", headers=user_a.headers).status_code == 401
    refresh = client.post(f"{V1}/auth/refresh", json={"refresh_token": user_a.tokens["refresh_token"]})
    assert refresh.status_code == 401


def test_password_change_revokes_every_session(client, user_a, user_b):
    second = client.post(
        f"{V1}/auth/login", json={"email": user_a.email, "password": PASSWORD}
    ).json()
    second_headers = {"Authorization": f"Bearer {second['access_token']}"}
    url = f"{V1}/users/me/password"

    wrong = client.post(
        url, json={"current_password": "Wrong-Pass-123!", "new_password": "VivaOnly-9753!"},
        headers=user_a.headers,
    )
    assert wrong.status_code == 401
    unchanged = client.post(
        url, json={"current_password": PASSWORD, "new_password": PASSWORD}, headers=user_a.headers
    )
    assert unchanged.status_code == 422
    too_short = client.post(
        url, json={"current_password": PASSWORD, "new_password": "short"}, headers=user_a.headers
    )
    assert too_short.status_code == 422
    assert client.get(f"{V1}/users/me", headers=user_a.headers).status_code == 200  # nothing changed

    ok = client.post(
        url, json={"current_password": PASSWORD, "new_password": "VivaOnly-9753!"},
        headers=user_a.headers,
    )
    assert ok.status_code == 204 and ok.content == b""
    assert client.get(f"{V1}/users/me", headers=user_a.headers).status_code == 401
    assert client.get(f"{V1}/users/me", headers=second_headers).status_code == 401
    assert client.post(
        f"{V1}/auth/refresh", json={"refresh_token": user_a.tokens["refresh_token"]}
    ).status_code == 401
    old = client.post(f"{V1}/auth/login", json={"email": user_a.email, "password": PASSWORD})
    new = client.post(f"{V1}/auth/login", json={"email": user_a.email, "password": "VivaOnly-9753!"})
    assert (old.status_code, new.status_code) == (401, 200)
    assert client.get(f"{V1}/users/me", headers=user_b.headers).status_code == 200


# --------------------------------------------------------------------------
# Categories
# --------------------------------------------------------------------------
def test_category_create_conflicts_and_per_owner_uniqueness(client, user_a, user_b):
    created = create(client, user_a, "/categories", category_body())
    assert created["name"] == "Groceries" and created["is_archived"] is False
    dup = client.post(f"{V1}/categories", json=category_body(name="GROCERIES"), headers=user_a.headers)
    assert dup.status_code == 409
    assert "constraint" not in dup.text.lower()
    other_type = client.post(
        f"{V1}/categories", json=category_body(type="income"), headers=user_a.headers
    )
    assert other_type.status_code == 201
    other_owner = client.post(f"{V1}/categories", json=category_body(), headers=user_b.headers)
    assert other_owner.status_code == 201
    assert items(client, "/categories", user_a.headers)["total"] == 8


def test_category_color_supports_unsigned_32_bit(client, user_a):
    created = create(client, user_a, "/categories", category_body(color_value=4294967295))
    assert created["color_value"] == 4294967295


@pytest.mark.parametrize(
    "over",
    [
        {"type": "savings"},
        {"color_value": -1},
        {"color_value": 4294967296},
        {"color_value": 1.5},
        {"color_value": "4293357312"},
        {"name": ""},
        {"name": "x" * 41},
        {"is_archived": "false"},
        {"unknown": 1},
    ],
)
def test_category_validation_422(client, user_a, over):
    response = client.post(f"{V1}/categories", json=category_body(**over), headers=user_a.headers)
    assert response.status_code == 422


def test_category_archive_restore_keeps_history(client, user_a):
    assert set_archived(client, user_a, "Food", True).status_code == 204
    active = items(client, "/categories", user_a.headers)
    assert active["total"] == 5 and "Food" not in {c["name"] for c in active["items"]}
    everything = items(client, "/categories", user_a.headers, include_archived=True)
    food = next(c for c in everything["items"] if c["name"] == "Food")
    assert everything["total"] == 6 and food["is_archived"] is True
    assert set_archived(client, user_a, "Food", False).status_code == 204
    assert items(client, "/categories", user_a.headers)["total"] == 6


def test_category_type_locked_once_referenced(client, user_a):
    food = user_a.cats["Food"]
    create(client, user_a, "/transactions", txn_body(food))
    page = items(client, "/categories", user_a.headers)
    food_row = next(c for c in page["items"] if c["id"] == food)
    body = {k: food_row[k] for k in ("name", "icon_key", "color_value", "is_archived")}
    changed = client.patch(
        f"{V1}/categories/{food}", json={**body, "type": "income"}, headers=user_a.headers
    )
    assert changed.status_code == 409
    renamed = client.patch(
        f"{V1}/categories/{food}", json={**body, "name": "Meals", "type": "expense"},
        headers=user_a.headers,
    )
    assert renamed.status_code == 204

    misc = create(client, user_a, "/categories", category_body(name="Misc"))
    retyped = client.patch(
        f"{V1}/categories/{misc['id']}", json=category_body(name="Misc", type="income"),
        headers=user_a.headers,
    )
    assert retyped.status_code == 204


def test_category_rename_conflict_returns_409_and_preserves_row(client, user_a):
    transport = user_a.cats["Transport"]
    response = client.patch(
        f"{V1}/categories/{transport}",
        json=category_body(name="FOOD", icon_key="transport", color_value=4280640491),
        headers=user_a.headers,
    )
    assert response.status_code == 409
    page = items(client, "/categories", user_a.headers)
    assert next(c for c in page["items"] if c["id"] == transport)["name"] == "Transport"


@pytest.mark.parametrize("path", ["/categories", "/transactions", "/budgets", "/reminders", "/templates"])
def test_list_parameters_are_validated(client, user_a, path):
    for params in ({"limit": 0}, {"limit": 201}, {"offset": -1}, {"limit": "abc"}):
        response = client.get(f"{V1}{path}", params=params, headers=user_a.headers)
        assert response.status_code == 422, params
    ok = client.get(f"{V1}{path}", params={"limit": 200, "offset": 0}, headers=user_a.headers)
    assert ok.status_code == 200
    assert isinstance(ok.json()["total"], int) and isinstance(ok.json()["items"], list)


def test_category_paging(client, user_a):
    first = items(client, "/categories", user_a.headers, limit=2, offset=0)
    last = items(client, "/categories", user_a.headers, limit=2, offset=4)
    beyond = items(client, "/categories", user_a.headers, limit=2, offset=10)
    assert (len(first["items"]), first["total"]) == (2, 6)
    assert (len(last["items"]), last["total"]) == (2, 6)
    assert (beyond["items"], beyond["total"]) == ([], 6)
    ids = [c["id"] for c in first["items"]] + [c["id"] for c in last["items"]]
    assert ids == sorted(ids) and len(set(ids)) == 4


# --------------------------------------------------------------------------
# Transactions
# --------------------------------------------------------------------------
def test_transaction_crud_roundtrip(client, user_a, db_session):
    food = user_a.cats["Food"]
    created = create(client, user_a, "/transactions", txn_body(food))
    assert created == {
        "id": created["id"],
        "category_id": food,
        "amount": "350.50",
        "transaction_date": "2026-10-12",
        "note": "Lunch",
    }
    assert isinstance(created["id"], int) and created["id"] > 0
    assert db_session.execute(select(Transaction.amount)).scalar_one() == Decimal("350.50")

    url = f"{V1}/transactions/{created['id']}"
    patched = client.patch(url, json=txn_body(food, amount="400.00"), headers=user_a.headers)
    assert patched.status_code == 204 and patched.content == b""
    page = items(client, "/transactions", user_a.headers)
    assert page["total"] == 1 and page["items"][0]["amount"] == "400.00"

    assert client.delete(url, headers=user_a.headers).status_code == 204
    assert items(client, "/transactions", user_a.headers)["total"] == 0
    assert client.delete(url, headers=user_a.headers).status_code == 404


@pytest.mark.parametrize(
    "amount",
    [350.5, 350, True, None, "", "abc", "0", "0.00", "-1.00", "350.501", "1e3", "1,000.00",
     " 5.00", "1000000000000.00"],
)
def test_transaction_rejects_bad_money(client, user_a, db_session, amount):
    body = txn_body(user_a.cats["Food"], amount=amount)
    response = client.post(f"{V1}/transactions", json=body, headers=user_a.headers)
    assert response.status_code == 422
    assert count(db_session, Transaction) == 0


@pytest.mark.parametrize(
    "sent,returned",
    [("0.01", "0.01"), ("350", "350.00"), ("350.5", "350.50"), ("999999999999.99", "999999999999.99")],
)
def test_transaction_money_is_exact_two_place_string(client, user_a, sent, returned):
    row = create(client, user_a, "/transactions", txn_body(user_a.cats["Food"], amount=sent))
    assert row["amount"] == returned and isinstance(row["amount"], str)


def test_small_amounts_sum_exactly(client, user_a):
    food = user_a.cats["Food"]
    create(client, user_a, "/transactions", txn_body(food, amount="0.10"))
    create(client, user_a, "/transactions", txn_body(food, amount="0.20"))
    page = items(client, "/transactions", user_a.headers)
    assert sum(Decimal(t["amount"]) for t in page["items"]) == Decimal("0.30")


@pytest.mark.parametrize(
    "over",
    [
        {"transaction_date": "2026-02-30"},
        {"transaction_date": "26-10-12"},
        {"transaction_date": "2026-10-12T00:00:00Z"},
        {"transaction_date": 20261012},
        {"note": "n" * 251},
        {"category_id": 0},
        {"category_id": "1"},
        {"user_id": 1},
    ],
)
def test_transaction_validation_422(client, user_a, over):
    body = {**txn_body(user_a.cats["Food"]), **over}
    assert client.post(f"{V1}/transactions", json=body, headers=user_a.headers).status_code == 422


def test_transaction_note_trimmed_and_optional(client, user_a):
    food = user_a.cats["Food"]
    body = {"category_id": food, "amount": "5.00", "transaction_date": "2026-11-01"}
    assert client.post(f"{V1}/transactions", json=body, headers=user_a.headers).status_code == 201
    spaced = create(client, user_a, "/transactions", txn_body(food, note="  Lunch  "))
    assert spaced["note"] == "Lunch"
    rows = items(client, "/transactions", user_a.headers)["items"]
    assert next(r for r in rows if r["transaction_date"] == "2026-11-01")["note"] == ""


def test_transaction_date_is_never_shifted(client, user_a):
    row = create(client, user_a, "/transactions", txn_body(user_a.cats["Food"], transaction_date="2026-11-01"))
    assert row["transaction_date"] == "2026-11-01"


def test_transaction_list_order_is_date_then_id(client, user_a):
    food = user_a.cats["Food"]
    for day in ("2026-11-03", "2026-11-01", "2026-11-01"):
        create(client, user_a, "/transactions", txn_body(food, transaction_date=day))
    rows = items(client, "/transactions", user_a.headers)["items"]
    assert [r["transaction_date"] for r in rows] == ["2026-11-01", "2026-11-01", "2026-11-03"]
    assert rows[0]["id"] < rows[1]["id"]


def test_transaction_category_rules(client, user_a, user_b, db_session):
    foreign = client.post(
        f"{V1}/transactions", json=txn_body(user_b.cats["Food"]), headers=user_a.headers
    )
    assert foreign.status_code == 404
    missing = client.post(f"{V1}/transactions", json=txn_body(999999), headers=user_a.headers)
    assert missing.status_code == 404
    assert count(db_session, Transaction) == 0

    food, shopping, transport = (user_a.cats[n] for n in ("Food", "Shopping", "Transport"))
    row = create(client, user_a, "/transactions", txn_body(food))
    assert set_archived(client, user_a, "Food", True).status_code == 204
    assert client.post(f"{V1}/transactions", json=txn_body(food), headers=user_a.headers).status_code == 409

    url = f"{V1}/transactions/{row['id']}"
    keep = client.patch(url, json=txn_body(food, amount="400.00"), headers=user_a.headers)
    assert keep.status_code == 204  # existing archived category may stay

    assert set_archived(client, user_a, "Shopping", True).status_code == 204
    switch_archived = client.patch(url, json=txn_body(shopping), headers=user_a.headers)
    assert switch_archived.status_code == 409
    switch_active = client.patch(url, json=txn_body(transport), headers=user_a.headers)
    assert switch_active.status_code == 204
    final = items(client, "/transactions", user_a.headers)["items"][0]
    assert final["category_id"] == transport


def test_transaction_paging_201_rows(client, user_a, user_b, db_session):
    rows = [
        Transaction(
            user_id=user_a.id,
            category_id=user_a.cats["Food"],
            amount=Decimal("1.00"),
            transaction_date=date(2026, 11, 1),
            note=f"n{i}",
        )
        for i in range(201)
    ]
    db_session.add_all(rows)
    db_session.add(
        Transaction(
            user_id=user_b.id,
            category_id=user_b.cats["Food"],
            amount=Decimal("1.00"),
            transaction_date=date(2026, 11, 1),
            note="b",
        )
    )
    db_session.commit()
    first = items(client, "/transactions", user_a.headers, limit=200, offset=0)
    second = items(client, "/transactions", user_a.headers, limit=200, offset=200)
    assert (len(first["items"]), first["total"]) == (200, 201)
    assert (len(second["items"]), second["total"]) == (1, 201)
    ids = [t["id"] for t in first["items"]] + [t["id"] for t in second["items"]]
    assert len(set(ids)) == 201
    assert items(client, "/transactions", user_b.headers)["total"] == 1


# --------------------------------------------------------------------------
# Budgets
# --------------------------------------------------------------------------
def test_budget_crud_and_uniqueness(client, user_a, db_session):
    food = user_a.cats["Food"]
    row = create(client, user_a, "/budgets", budget_body(food))
    assert row == {
        "id": row["id"],
        "category_id": food,
        "month_start": "2026-10-01",
        "limit_amount": "10000.00",
    }
    duplicate = client.post(f"{V1}/budgets", json=budget_body(food), headers=user_a.headers)
    assert duplicate.status_code == 409
    assert count(db_session, Budget) == 1

    november = create(client, user_a, "/budgets", budget_body(food, month_start="2026-11-01"))
    assert items(client, "/budgets", user_a.headers)["total"] == 2

    before = items(client, "/budgets", user_a.headers)
    clash = client.patch(
        f"{V1}/budgets/{row['id']}", json=budget_body(food, month_start="2026-11-01"),
        headers=user_a.headers,
    )
    assert clash.status_code == 409
    assert items(client, "/budgets", user_a.headers) == before

    raised = client.patch(
        f"{V1}/budgets/{row['id']}", json=budget_body(food, limit_amount="15000.00"),
        headers=user_a.headers,
    )
    assert raised.status_code == 204
    rows = {b["id"]: b for b in items(client, "/budgets", user_a.headers)["items"]}
    assert rows[row["id"]]["limit_amount"] == "15000.00"
    assert november["id"] in rows


def test_budget_rules(client, user_a, user_b):
    income = client.post(
        f"{V1}/budgets", json=budget_body(user_a.cats["Salary"]), headers=user_a.headers
    )
    assert income.status_code == 409
    not_first = client.post(
        f"{V1}/budgets", json=budget_body(user_a.cats["Food"], month_start="2026-10-15"),
        headers=user_a.headers,
    )
    assert not_first.status_code == 422
    foreign = client.post(
        f"{V1}/budgets", json=budget_body(user_b.cats["Food"]), headers=user_a.headers
    )
    assert foreign.status_code == 404
    numeric = client.post(
        f"{V1}/budgets", json=budget_body(user_a.cats["Food"], limit_amount=100), headers=user_a.headers
    )
    assert numeric.status_code == 422
    zero = client.post(
        f"{V1}/budgets", json=budget_body(user_a.cats["Food"], limit_amount="0.00"), headers=user_a.headers
    )
    assert zero.status_code == 422
    assert items(client, "/budgets", user_a.headers)["total"] == 0


def test_budget_edit_allows_original_archived_category_and_delete_keeps_history(client, user_a):
    food = user_a.cats["Food"]
    create(client, user_a, "/transactions", txn_body(food))
    row = create(client, user_a, "/budgets", budget_body(food))
    assert set_archived(client, user_a, "Food", True).status_code == 204
    edit = client.patch(
        f"{V1}/budgets/{row['id']}", json=budget_body(food, limit_amount="1500.00"),
        headers=user_a.headers,
    )
    assert edit.status_code == 204
    new_archived = client.post(
        f"{V1}/budgets", json=budget_body(food, month_start="2026-11-01"), headers=user_a.headers
    )
    assert new_archived.status_code == 409

    assert client.delete(f"{V1}/budgets/{row['id']}", headers=user_a.headers).status_code == 204
    assert items(client, "/budgets", user_a.headers)["total"] == 0
    assert items(client, "/transactions", user_a.headers)["total"] == 1
    assert client.delete(f"{V1}/budgets/{row['id']}", headers=user_a.headers).status_code == 404


# --------------------------------------------------------------------------
# Reminders
# --------------------------------------------------------------------------
def test_reminder_roundtrip_preserves_instant_and_zone(client, user_a):
    row = create(
        client,
        user_a,
        "/reminders",
        reminder_body(scheduled_at="2030-10-18T09:00:00+05:00", repeat_type="monthly"),
    )
    assert row == {
        "id": row["id"],
        "title": "Internet bill",
        "scheduled_at": "2030-10-18T04:00:00Z",
        "timezone": "Asia/Karachi",
        "repeat_type": "monthly",
        "is_enabled": True,
    }


@pytest.mark.parametrize(
    "over",
    [
        {"scheduled_at": "2030-10-18T04:00:00"},
        {"scheduled_at": "not-a-date"},
        {"scheduled_at": 1900000000},
        {"timezone": "Mars/Olympus"},
        {"timezone": ""},
        {"repeat_type": "weekly"},
        {"title": ""},
        {"title": "t" * 121},
        {"is_enabled": "yes"},
        {"scheduled_at": "2000-01-01T00:00:00Z"},  # enabled one-time in the past
    ],
)
def test_reminder_validation_422(client, user_a, over):
    response = client.post(f"{V1}/reminders", json=reminder_body(**over), headers=user_a.headers)
    assert response.status_code == 422
    assert items(client, "/reminders", user_a.headers)["total"] == 0


def test_reminder_past_rules(client, user_a, db_session):
    past = "2000-01-01T00:00:00Z"
    disabled_once = client.post(
        f"{V1}/reminders", json=reminder_body(scheduled_at=past, is_enabled=False), headers=user_a.headers
    )
    monthly = client.post(
        f"{V1}/reminders", json=reminder_body(scheduled_at=past, repeat_type="monthly"), headers=user_a.headers
    )
    assert (disabled_once.status_code, monthly.status_code) == (201, 201)

    db_session.add(
        Reminder(
            user_id=user_a.id,
            title="Old",
            scheduled_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            timezone="Asia/Karachi",
            repeat_type="once",
            is_enabled=True,
        )
    )
    db_session.commit()
    old = next(r for r in items(client, "/reminders", user_a.headers)["items"] if r["title"] == "Old")
    url = f"{V1}/reminders/{old['id']}"
    body = reminder_body(title="Old", scheduled_at="2020-01-01T00:00:00Z", is_enabled=False)
    assert client.patch(url, json=body, headers=user_a.headers).status_code == 204
    again = client.patch(url, json={**body, "is_enabled": True}, headers=user_a.headers)
    assert again.status_code == 422
    stored = next(r for r in items(client, "/reminders", user_a.headers)["items"] if r["id"] == old["id"])
    assert stored["is_enabled"] is False  # still listed, still disabled


def test_reminder_delete_leaves_transactions(client, user_a):
    create(client, user_a, "/transactions", txn_body(user_a.cats["Food"]))
    row = create(client, user_a, "/reminders", reminder_body())
    assert client.delete(f"{V1}/reminders/{row['id']}", headers=user_a.headers).status_code == 204
    assert items(client, "/reminders", user_a.headers)["total"] == 0
    assert items(client, "/transactions", user_a.headers)["total"] == 1
    assert client.delete(f"{V1}/reminders/{row['id']}", headers=user_a.headers).status_code == 404


# --------------------------------------------------------------------------
# Templates
# --------------------------------------------------------------------------
def test_template_create_never_creates_a_transaction(client, user_a):
    row = create(client, user_a, "/templates", template_body(user_a.cats["Food"]))
    assert row == {
        "id": row["id"],
        "category_id": user_a.cats["Food"],
        "name": "Lunch",
        "amount": "350.00",
        "note": "Lunch",
    }
    assert items(client, "/transactions", user_a.headers)["total"] == 0


def test_template_rules_and_archived_category_flow(client, user_a, user_b):
    transport, food = user_a.cats["Transport"], user_a.cats["Food"]
    numeric = client.post(
        f"{V1}/templates", json=template_body(food, amount=350), headers=user_a.headers
    )
    assert numeric.status_code == 422
    foreign = client.post(f"{V1}/templates", json=template_body(user_b.cats["Food"]), headers=user_a.headers)
    assert foreign.status_code == 404

    row = create(client, user_a, "/templates", template_body(transport, name="Bus fare", amount="100.00"))
    assert set_archived(client, user_a, "Transport", True).status_code == 204
    assert client.post(f"{V1}/templates", json=template_body(transport), headers=user_a.headers).status_code == 409

    listed = items(client, "/templates", user_a.headers)
    assert listed["total"] == 1 and listed["items"][0]["name"] == "Bus fare"

    url = f"{V1}/templates/{row['id']}"
    keep_archived = client.patch(url, json=template_body(transport, name="Bus"), headers=user_a.headers)
    assert keep_archived.status_code == 409
    reassign = client.patch(
        url, json=template_body(food, name="Bus", amount="120.00"), headers=user_a.headers
    )
    assert reassign.status_code == 204
    after = items(client, "/templates", user_a.headers)["items"][0]
    assert (after["category_id"], after["amount"], after["name"]) == (food, "120.00", "Bus")


def test_deleting_template_keeps_confirmed_transaction(client, user_a):
    food = user_a.cats["Food"]
    template = create(client, user_a, "/templates", template_body(food))
    create(client, user_a, "/transactions", txn_body(food, amount="350.00"))
    assert client.delete(f"{V1}/templates/{template['id']}", headers=user_a.headers).status_code == 204
    assert items(client, "/templates", user_a.headers)["total"] == 0
    assert items(client, "/transactions", user_a.headers)["total"] == 1
    assert client.delete(f"{V1}/templates/{template['id']}", headers=user_a.headers).status_code == 404


# --------------------------------------------------------------------------
# Cross-owner isolation (API and database)
# --------------------------------------------------------------------------
def test_cross_owner_isolation_on_every_resource(client, user_a, user_b):
    food = user_a.cats["Food"]
    txn = create(client, user_a, "/transactions", txn_body(food, amount="10.00"))
    budget = create(client, user_a, "/budgets", budget_body(food))
    reminder = create(client, user_a, "/reminders", reminder_body())
    template = create(client, user_a, "/templates", template_body(food))

    cases = [
        ("transactions", txn["id"], txn_body(user_b.cats["Food"], amount="99.00")),
        ("budgets", budget["id"], budget_body(user_b.cats["Food"], limit_amount="1.00")),
        ("reminders", reminder["id"], reminder_body(title="Hijacked")),
        ("templates", template["id"], template_body(user_b.cats["Food"], name="Hijacked")),
    ]
    for resource, resource_id, body in cases:
        url = f"{V1}/{resource}/{resource_id}"
        assert client.patch(url, json=body, headers=user_b.headers).status_code == 404, resource
        assert client.delete(url, headers=user_b.headers).status_code == 404, resource
        assert items(client, f"/{resource}", user_b.headers) == {"items": [], "total": 0}, resource

    category_patch = client.patch(
        f"{V1}/categories/{food}", json=category_body(name="Hijacked"), headers=user_b.headers
    )
    assert category_patch.status_code == 404
    b_ids = {c["id"] for c in items(client, "/categories", user_b.headers)["items"]}
    assert not b_ids & set(user_a.cats.values())

    # B cannot attach records to A's category.
    for path, body in (
        ("/transactions", txn_body(food)),
        ("/budgets", budget_body(food, month_start="2026-12-01")),
        ("/templates", template_body(food)),
    ):
        assert client.post(f"{V1}{path}", json=body, headers=user_b.headers).status_code == 404

    # A's data is untouched.
    assert items(client, "/transactions", user_a.headers)["items"][0]["amount"] == "10.00"
    assert items(client, "/budgets", user_a.headers)["items"][0]["limit_amount"] == "10000.00"
    assert items(client, "/reminders", user_a.headers)["items"][0]["title"] == "Internet bill"
    assert items(client, "/templates", user_a.headers)["items"][0]["name"] == "Lunch"
    assert next(
        c for c in items(client, "/categories", user_a.headers)["items"] if c["id"] == food
    )["name"] == "Food"


def test_db_composite_fk_rejects_cross_owner_category(db_session, user_a, user_b):
    before = count(db_session, Transaction)
    db_session.add(
        Transaction(
            user_id=user_a.id,
            category_id=user_b.cats["Food"],
            amount=Decimal("5.00"),
            transaction_date=date(2026, 11, 1),
            note="",
        )
    )
    with pytest.raises(IntegrityError) as caught:
        db_session.commit()
    db_session.rollback()
    assert caught.value.orig.diag.constraint_name == "fk_transactions_category_owner"
    assert count(db_session, Transaction) == before


def test_db_unique_budget_and_check_constraints(db_session, user_a):
    food = user_a.cats["Food"]
    db_session.add(
        Budget(user_id=user_a.id, category_id=food, month_start=date(2026, 11, 1), limit_amount=Decimal("10.00"))
    )
    db_session.commit()

    db_session.add(
        Budget(user_id=user_a.id, category_id=food, month_start=date(2026, 11, 1), limit_amount=Decimal("20.00"))
    )
    with pytest.raises(IntegrityError) as dup:
        db_session.commit()
    db_session.rollback()
    assert dup.value.orig.diag.constraint_name == "uq_budgets_user_category_month"
    assert count(db_session, Budget) == 1

    db_session.add(
        Budget(user_id=user_a.id, category_id=food, month_start=date(2026, 12, 15), limit_amount=Decimal("20.00"))
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    db_session.add(
        Transaction(
            user_id=user_a.id,
            category_id=food,
            amount=Decimal("0.00"),
            transaction_date=date(2026, 11, 1),
            note="",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
    assert count(db_session, Budget) == 1 and count(db_session, Transaction) == 0


def test_db_email_and_category_name_are_case_insensitive_unique(db_session, user_a):
    db_session.add(User(full_name="X", email="Owner.A@example.org", password_hash="x"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    db_session.add(
        Category(user_id=user_a.id, name="fOOd", type="expense", icon_key="food", color_value=1)
    )
    with pytest.raises(IntegrityError) as caught:
        db_session.commit()
    db_session.rollback()
    assert caught.value.orig.diag.constraint_name == "uq_categories_user_type_name_lower"


# --------------------------------------------------------------------------
# Presentation fixture (Steps 4.10 - 4.12)
# --------------------------------------------------------------------------
def test_presentation_fixture_totals(client, user_a):
    c = user_a.cats
    rows = [
        (c["Allowance"], "30000.00", "2026-11-01", "Monthly allowance"),
        (c["Food"], "8500.00", "2026-11-01", "Food spending"),
        (c["Transport"], "1500.00", "2026-11-01", "Bus fares"),
        (c["Shopping"], "2200.00", "2026-11-01", "Stationery and supplies"),
        (c["Allowance"], "25000.00", "2026-10-01", "Previous allowance"),
        (c["Food"], "7500.00", "2026-10-05", "Previous food spending"),
    ]
    for category_id, amount, day, note in rows:
        create(client, user_a, "/transactions", txn_body(category_id, amount=amount, transaction_date=day, note=note))
    create(client, user_a, "/budgets", budget_body(c["Food"], month_start="2026-11-01", limit_amount="10000.00"))
    create(client, user_a, "/budgets", budget_body(c["Transport"], month_start="2026-11-01", limit_amount="5000.00"))
    create(client, user_a, "/templates", template_body(c["Food"], name="Lunch", amount="350.00", note="Lunch"))
    create(client, user_a, "/templates", template_body(c["Transport"], name="Bus fare", amount="100.00", note="Bus fare"))

    transactions = items(client, "/transactions", user_a.headers)
    assert transactions["total"] == 6
    assert items(client, "/budgets", user_a.headers)["total"] == 2
    assert items(client, "/templates", user_a.headers)["total"] == 2
    assert items(client, "/reminders", user_a.headers) == {"items": [], "total": 0}

    income_ids = {c["Allowance"], c["Salary"]}

    def totals(month: str):
        income = expense = Decimal("0")
        for t in transactions["items"]:
            if t["transaction_date"].startswith(month):
                if t["category_id"] in income_ids:
                    income += Decimal(t["amount"])
                else:
                    expense += Decimal(t["amount"])
        return income, expense

    assert totals("2026-11") == (Decimal("30000.00"), Decimal("12200.00"))
    assert totals("2026-10") == (Decimal("25000.00"), Decimal("7500.00"))
    food_spent = sum(
        Decimal(t["amount"])
        for t in transactions["items"]
        if t["category_id"] == c["Food"] and t["transaction_date"].startswith("2026-11")
    )
    assert food_spent / Decimal("10000.00") == Decimal("0.85")