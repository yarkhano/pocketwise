from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

import auth
import budgets
import categories
from database import engine, settings
import reminders
import templates
import transactions

logger = logging.getLogger("pocketwise")
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(levelname)s:     %(message)s"))
    logger.addHandler(handler)
logger.propagate = False

_SENSITIVE_LOC_TOKENS = {"password", "current_password", "new_password", "refresh_token", "access_token", "token"}


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    try:
        with engine.connect() as conn:
            result = conn.execute(text("SELECT 1")).scalar_one()
            if result != 1:
                raise RuntimeError("Database readiness check returned unexpected result")
        logger.info("Database connection OK")
        yield
    finally:
        engine.dispose()


app = FastAPI(title=settings.app_name, lifespan=lifespan)

if settings.cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    safe_errors: list[dict[str, object]] = []
    for err in exc.errors():
        loc = list(err.get("loc", ()))
        is_sensitive = any(str(part).lower() in _SENSITIVE_LOC_TOKENS for part in loc)
        msg = "Invalid value" if is_sensitive else str(err.get("msg", "Invalid input"))
        safe_errors.append({"loc": loc, "msg": msg, "type": err.get("type", "value_error")})
    return JSONResponse(status_code=422, content={"detail": safe_errors})


for router in (
    auth.router,
    categories.router,
    transactions.router,
    budgets.router,
    reminders.router,
    templates.router,
):
    app.include_router(router, prefix="/api/v1")