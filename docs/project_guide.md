# PocketWise project guide

Living record of decisions, the contract, and acceptance evidence.
**Rule:** every claim needs a reproducible action and an observed result. Anything not run is marked **Untested**.
Never paste real tokens, passwords or financial data; redact screenshots.

## 1. Build steps (in order)

1. PostgreSQL service running; role `pocketwise` (no superuser/createdb/createrole); databases `pocketwise` and `pocketwise_test`.
2. `backend/.venv` created with Python 3.12; `pip install -r requirements.txt`; `pip check` clean.
3. `backend/.env` completed (no `change-me` values); `git check-ignore backend/.env` prints the path.
4. `alembic upgrade head` -> `alembic current` shows `0001 (head)`; `\dt` shows seven tables plus `alembic_version`.
5. Uvicorn from `backend/`; log shows `Database connection OK`; `/openapi.json` has 26 `/api/v1` operations.
6. `pytest -q test_api.py` passes against `pocketwise_test`.
7. Flutter run with `--dart-define=API_BASE_URL=...`; register, log in, add an expense.
8. Phone: `adb reverse tcp:8000 tcp:8000`, run on device, check one reminder notification.

## 2. Contract ledger (26 operations)

| # | Method and path | Success | Owner |
|---|---|---|---|
| 1 | POST /auth/register | 201 empty | public |
| 2 | POST /auth/login | 200 token pair | public |
| 3 | POST /auth/refresh | 200 token pair | refresh credential |
| 4 | POST /auth/logout | 204 | refresh credential |
| 5 | GET /users/me | 200 profile (4 keys) | bearer |
| 6 | PATCH /users/me | 204 | bearer |
| 7 | POST /users/me/password | 204 | bearer + current password |
| 8-10 | GET, POST /categories; PATCH /categories/{id} | 200 page / 201 / 204 | bearer |
| 11-14 | GET, POST /transactions; PATCH, DELETE /transactions/{id} | 200 / 201 / 204 / 204 | bearer |
| 15-18 | GET, POST /budgets; PATCH, DELETE /budgets/{id} | 200 / 201 / 204 / 204 | bearer |
| 19-22 | GET, POST /reminders; PATCH, DELETE /reminders/{id} | 200 / 201 / 204 / 204 | bearer |
| 23-26 | GET, POST /templates; PATCH, DELETE /templates/{id} | 200 / 201 / 204 / 204 | bearer |

No report, CSV, upload, admin or per-id GET route exists. `backend/reports.py` is a reserved empty module and is not included.

## 3. Wire dictionary

| Dart | JSON key | SQL |
|---|---|---|
| amountPaisa / limitPaisa | `amount` / `limit_amount` (string `"350.50"`) | `numeric(14,2)` |
| date | `transaction_date` (`YYYY-MM-DD`) | `date` |
| month | `month_start` (day one) | `date` |
| colorValue | `color_value` (unsigned ARGB int) | `bigint` |
| scheduledAt + timezone | `scheduled_at` (UTC `...Z`), `timezone` (IANA) | `timestamptz`, `text` |

Lists return `{"items": [...], "total": <int>}`; `total` is counted for the owner before paging.

## 4. Ownership and security decisions

* Identity is derived from the bearer and a live, unrevoked, unexpired `auth_sessions` row. A signed token alone is not enough.
* Every owned query filters by `user_id`. Foreign and missing ids both return 404.
* Composite FKs `(user_id, category_id) -> categories(user_id, id)` stop cross-owner links even if a handler is wrong.
* Categories are never hard-deleted (archive via PATCH). The type of a referenced category cannot change (409).
* New transactions, budgets and templates require an owned **active** category. Existing transactions and budgets may keep an archived one; templates must always target an active one.
* Budgets require an expense category and one limit per owner/category/month (unique constraint, 409).
* Passwords: Argon2 (`pwdlib`). Refresh tokens: opaque random, SHA-256 digest stored, rotated under a row lock, absolute expiry kept.
* Access token claims: `sub` (string user id), `sid`, `typ=access`, `iat`, `exp`; algorithm fixed to HS256.
* Validation errors never echo submitted values. Unhandled errors return a generic 500 and log only the exception class.

## 5. Status policy (UNCONFIRMED U10, proposed and implemented)

| Situation | Status |
|---|---|
| Incorrect current password on password change | 401 |
| Unchanged or invalid new password | 422 |
| New transaction/budget/template using an owned archived category | 409 |
| Duplicate category name or budget month | 409 |
| Enabled one-time reminder in the past | 422 |
| Rate limit exceeded | 429 |

## 6. Decisions on the UNCONFIRMED checklist (Chapter 13)

| Item | Decision / current state |
|---|---|
| 13.1 Installed Flutter revision | Record `enterDemo` vs `_initialize` result here: ______ |
| 13.2 Presentation accounts | Ordinary registered accounts only; no plaintext credentials migrate |
| 13.3 Default categories | Six: Food, Transport, Shopping, Bills (expense); Allowance, Salary (income) |
| 13.4 HTTP write policy | 201 empty on create, 204 empty on edit/delete, as implemented |
| 13.5 Session policy | Opaque rotating refresh, 15-minute access, 7-day absolute session |
| 13.6 Native device behavior | Untested until run on the classroom phone |
| 13.7 Deployment | Local Windows + Compose only; no deployed service assumed |
| 13.8 Fixture email | Use `student@example.org` (reserved `.example` domain is rejected by the email validator) |
| 13.9 Seed rehearsal | Clock frozen at 2026-11-01 Asia/Karachi; password `VivaOnly-2468!` is a disposable fixture |

Known data note: the Shopping color is stored as `4287837162` (hex `FF9333EA`); an earlier table row listing `4287838954` was inconsistent with its own hex value.

## 7. Seed fixture (Steps 4.10 to 4.12)

Fresh owner only; re-posting doubles totals. Expected after seeding:
6 categories, 6 transactions, 2 budgets, 0 reminders, 2 templates.

| | November 2026 | October 2026 |
|---|---|---|
| Income | 30000.00 | 25000.00 |
| Expense | 12200.00 | 7500.00 |
| Net | 17800.00 | 17500.00 |
| Food budget | 85% | n/a |
| Transport budget | 30% | n/a |

Automated check: `test_presentation_fixture_totals` in `backend/test_api.py`.

## 8. Acceptance evidence

Date: ____  Revision: ____  OS: ____  Python/PostgreSQL/Flutter versions: ____

| # | Action | Expected | Observed | Status |
|---|---|---|---|---|
| 1 | Register A and B, log in as A | 201, 200 | | Untested |
| 2 | A: Food limit 1000, expense 850 | 85%, net -850 | | Untested |
| 3 | Create template, cancel its form, then confirm once | count unchanged, then +1 | | Untested |
| 4 | Log in as B, edit/delete A's ids via /docs | 404, A unchanged | | Untested |
| 5 | Restart API, log in as A | records persist | | Untested |
| 6 | Rotate refresh once, replay the old one | 200, then 401 | | Untested |
| 7 | Change password | old access/refresh/password fail, new works | | Untested |
| 8 | Back up, restore into `pocketwise_restore`, compare a 350.50 row | identical | | Untested |
| 9 | `pytest -q test_api.py` | exit 0 | | Untested |
| 10 | Android reminder delivery on the real phone | one notification | | Untested |
| 11 | Chrome-only run | editing works; delivery not proven | | Untested |

Frontend unit tests passing is not evidence that this backend works. Mark each row Passed, Failed or Untested honestly.

## 9. Operations

* Migrations: run once per deploy (`alembic upgrade head`), never per worker. Fix mistakes with a new revision, never by editing history or `alembic stamp`.
* Backups: `scripts/backup_database.sh`; recovery proof: `scripts/restore_database.sh` into a new database plus a known-row comparison.
* Rate limiting: in-process only; use a trusted proxy or shared limiter for multiple workers.
* Production: HTTPS reverse proxy, PostgreSQL off the public network, separate migration and runtime database roles, secrets from the deployment environment.

## 10. Out of scope

Uploads, CSV/report endpoints, server-side notifications, admin roles, idempotency keys, cursor pagination.
Any of these needs an agreed contract change on both sides first.