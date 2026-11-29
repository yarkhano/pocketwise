"""Identity: register, login, refresh, logout, current_user, /users/me routes.

Financial CRUD lives in the resource routers. Every protected route derives the
owner from the verified bearer token plus a live, unrevoked auth_sessions row.
"""
import hashlib
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import InvalidTokenError
from pwdlib import PasswordHash
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db, settings
from models import AuthSession, Category, User
from schemas import (
    LoginInput,
    PasswordInput,
    ProfileInput,
    ProfileOutput,
    RefreshInput,
    RegisterInput,
    TokenPair,
)

router = APIRouter(tags=["auth"])
bearer_scheme = HTTPBearer(auto_error=False)

ACCESS_TOKEN_TYPE = "access"

_hasher = PasswordHash.recommended()
# Verified for unknown accounts so timing does not reveal whether an email exists.
_DUMMY_HASH = _hasher.hash("pocketwise-dummy-password-for-timing")

# (name, type, icon_key, unsigned ARGB color_value)
DEFAULT_CATEGORIES: tuple[tuple[str, str, str, int], ...] = (
    ("Food", "expense", "food", 4293357312),
    ("Transport", "expense", "transport", 4280640491),
    ("Shopping", "expense", "shopping", 4287837162),
    ("Bills", "expense", "bills", 4278751666),
    ("Allowance", "income", "allowance", 4278746971),
    ("Salary", "income", "salary", 4280640491),
)


# --------------------------------------------------------------------------
# In-process rate limiter (register / login / refresh / password change)
# --------------------------------------------------------------------------
class RateLimiter:
    """Sliding-window limiter. Per-process only: use a trusted reverse proxy or a
    shared limiter when running several workers."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window_seconds: int) -> int | None:
        """Record an attempt. Return None if allowed, else seconds to wait."""
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= limit:
                return max(1, int(hits[0] + window_seconds - now) + 1)
            hits.append(now)
            if len(self._hits) > 10_000:
                self._prune(cutoff)
            return None

    def _prune(self, cutoff: float) -> None:
        for key in [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]:
            del self._hits[key]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def reset_rate_limits() -> None:
    limiter.reset()


def rate_limited(scope: str):
    def dependency(request: Request) -> None:
        host = request.client.host if request.client else "unknown"
        retry_after = limiter.check(
            f"{scope}:{host}",
            settings.rate_limit_attempts,
            settings.rate_limit_window_seconds,
        )
        if retry_after is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many attempts. Please try again later.",
                headers={"Retry-After": str(retry_after)},
            )

    return dependency


register_limit = rate_limited("register")
login_limit = rate_limited("login")
refresh_limit = rate_limited("refresh")
password_limit = rate_limited("password")


# --------------------------------------------------------------------------
# Credential helpers
# --------------------------------------------------------------------------
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _unauthorized(detail: str = "Invalid or expired credentials.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _create_access_token(user_id: int, session_id: int) -> str:
    now = _now()
    expires = now + timedelta(minutes=settings.access_token_expire_minutes)
    claims = {
        "sub": str(user_id),
        "sid": session_id,
        "typ": ACCESS_TOKEN_TYPE,
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
    }
    return jwt.encode(claims, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def _decode_access_token(token: str) -> tuple[int, int]:
    """Return (user_id, session_id) or raise 401. Algorithm is fixed by settings."""
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "iat", "sub", "sid", "typ"]},
        )
    except InvalidTokenError:
        raise _unauthorized() from None
    if claims.get("typ") != ACCESS_TOKEN_TYPE:
        raise _unauthorized()
    try:
        user_id = int(claims["sub"])
        session_id = claims["sid"]
        if not isinstance(session_id, int) or isinstance(session_id, bool):
            raise ValueError
    except (TypeError, ValueError):
        raise _unauthorized() from None
    return user_id, session_id


def issue_pair(user: User, session: AuthSession, db: Session) -> TokenPair:
    """Generate a fresh opaque refresh credential, store only its digest on the
    session, and sign an access token bound to that session. Caller commits."""
    refresh_token = secrets.token_urlsafe(48)
    session.refresh_token_hash = _digest(refresh_token)
    db.add(session)
    db.flush()
    access_token = _create_access_token(user.id, session.id)
    return TokenPair(access_token=access_token, refresh_token=refresh_token)


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Verify the bearer and require a live (unrevoked, unexpired) session that
    belongs to the token's subject."""
    if credentials is None:
        raise _unauthorized("Not authenticated.")
    user_id, session_id = _decode_access_token(credentials.credentials)
    user = db.execute(
        select(User)
        .join(AuthSession, AuthSession.user_id == User.id)
        .where(
            User.id == user_id,
            AuthSession.id == session_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > _now(),
        )
    ).scalar_one_or_none()
    if user is None:
        raise _unauthorized()
    return user


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------
@router.post(
    "/auth/register",
    status_code=status.HTTP_201_CREATED,
    response_class=Response,
    dependencies=[Depends(register_limit)],
)
def register(payload: RegisterInput, db: Session = Depends(get_db)) -> Response:
    password_hash = _hasher.hash(payload.password)
    user = User(
        full_name=payload.full_name,
        email=payload.email,
        password_hash=password_hash,
        reminders_enabled=False,
    )
    try:
        db.add(user)
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        ) from None

    try:
        db.add_all(
            Category(
                user_id=user.id,
                name=name,
                type=category_type,
                icon_key=icon_key,
                color_value=color_value,
                is_archived=False,
            )
            for name, category_type, icon_key, color_value in DEFAULT_CATEGORIES
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return Response(status_code=status.HTTP_201_CREATED)


@router.post(
    "/auth/login",
    response_model=TokenPair,
    dependencies=[Depends(login_limit)],
)
def login(payload: LoginInput, db: Session = Depends(get_db)) -> TokenPair:
    user = db.execute(select(User).where(User.email == payload.email)).scalar_one_or_none()
    if user is None:
        _hasher.verify(payload.password, _DUMMY_HASH)
        valid = False
    else:
        valid = _hasher.verify(payload.password, user.password_hash)
    if user is None or not valid:
        raise _unauthorized("Invalid email or password.")

    now = _now()
    try:
        db.execute(
            delete(AuthSession).where(
                AuthSession.user_id == user.id, AuthSession.expires_at < now
            )
        )
        session = AuthSession(
            user_id=user.id,
            refresh_token_hash="",
            expires_at=now + timedelta(days=settings.refresh_token_expire_days),
        )
        pair = issue_pair(user, session, db)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return pair


@router.post(
    "/auth/refresh",
    response_model=TokenPair,
    dependencies=[Depends(refresh_limit)],
)
def refresh(payload: RefreshInput, db: Session = Depends(get_db)) -> TokenPair:
    session = db.execute(
        select(AuthSession)
        .where(AuthSession.refresh_token_hash == _digest(payload.refresh_token))
        .with_for_update()
    ).scalar_one_or_none()
    if session is None or session.revoked_at is not None or session.expires_at <= _now():
        db.rollback()
        raise _unauthorized("Invalid or expired refresh token.")
    user = db.get(User, session.user_id)
    if user is None:
        db.rollback()
        raise _unauthorized("Invalid or expired refresh token.")
    try:
        pair = issue_pair(user, session, db)  # replaces digest, keeps expires_at
        db.commit()
    except Exception:
        db.rollback()
        raise
    return pair


@router.post(
    "/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def logout(payload: RefreshInput, db: Session = Depends(get_db)) -> Response:
    try:
        db.execute(
            update(AuthSession)
            .where(
                AuthSession.refresh_token_hash == _digest(payload.refresh_token),
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=_now())
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/users/me", response_model=ProfileOutput)
def get_profile(user: User = Depends(current_user)) -> ProfileOutput:
    return ProfileOutput.model_validate(user)


@router.patch(
    "/users/me",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def update_profile(
    payload: ProfileInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    try:
        user.full_name = payload.full_name
        user.reminders_enabled = payload.reminders_enabled
        db.commit()
    except Exception:
        db.rollback()
        raise
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/users/me/password",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    dependencies=[Depends(password_limit)],
)
def change_password(
    payload: PasswordInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    if not _hasher.verify(payload.current_password, user.password_hash):
        raise _unauthorized("Current password is incorrect.")
    new_hash = _hasher.hash(payload.new_password)
    try:
        user.password_hash = new_hash
        db.execute(
            update(AuthSession)
            .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=_now())
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return Response(status_code=status.HTTP_204_NO_CONTENT)