# PocketWise

Personal PKR expense tracker: Flutter frontend (`frontend/`) and a FastAPI +
PostgreSQL backend (`backend/`). The backend implements exactly the 26 HTTP
operations under `/api/v1` that the existing Flutter `Api` class calls.

> Net on the dashboard is recorded income minus recorded expenses for the period,
> not a bank balance.

## Verified versions (record yours after `pip check` passes)

| Component | Version |
|---|---|
| Python | 3.12 |
| PostgreSQL | 18.x |
| FastAPI / SQLAlchemy / Alembic / Pydantic | 0.162.0 / 2.1.6 / 1.20.1 / 2.14.2 |
| Flutter packages | see `frontend/pubspec.lock` |

## Layout and working directories

| Command type | Run from |
|---|---|
| Python, Alembic, pytest, Uvicorn | `backend/` (venv interpreter) |
| Flutter | `frontend/` |
| Docker Compose, `scripts/*.sh` | project root |

## 1. Database (Windows PowerShell)

```powershell
Set-Location C:\Users\Personal\Documents\pocketwise
pg_isready -h localhost -p 5432
createuser -h localhost -U postgres --pwprompt --no-superuser --no-createdb --no-createrole pocketwise
createdb   -h localhost -U postgres -O pocketwise pocketwise
createdb   -h localhost -U postgres -O pocketwise pocketwise_test   # disposable, for pytest
psql -h localhost -U pocketwise -d pocketwise -c "SELECT current_user, current_database(), 1 AS connection_ok;"
```

The application role is **not** a superuser. Never switch PostgreSQL authentication to `trust`.

## 2. Backend setup

```powershell
Set-Location C:\Users\Personal\Documents\pocketwise\backend
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
git check-ignore .env            # must print .env
```

Edit `backend/.env` (it is git-ignored). **Every value containing `change-me` must be replaced**,
or the app refuses to start:

* `DATABASE_URL` - `postgresql+psycopg://pocketwise:<password>@localhost:5432/pocketwise`
  (host `localhost` on Windows, `db` only inside Compose; percent-encode special characters in the password)
* `TEST_DATABASE_URL` - same, database `pocketwise_test`
* `JWT_SECRET_KEY` - `python -c "import secrets; print(secrets.token_urlsafe(48))"`

## 3. Migrate and run

```powershell
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\alembic.exe current          # 0001 (head)
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Expect `Database connection OK` in the log. Open http://127.0.0.1:8000/docs
(Swagger; disabled when `APP_ENV=production`).

Do not use `create_all` and never edit an applied migration: add a new revision.
Test a downgrade only in a disposable database
(`alembic upgrade head` -> `downgrade base` -> `upgrade head`).

## 4. Tests

```powershell
Set-Location C:\Users\Personal\Documents\pocketwise\backend
.\.venv\Scripts\python.exe -m pytest -q test_api.py
```

The suite refuses to run unless `TEST_DATABASE_URL` names a database containing `test` that is
different from `DATABASE_URL`. It drops and rebuilds that database's tables from the Alembic
migrations. Never point it at real data.

## 5. Docker Compose (db + one-shot migration + API)

```bash
docker compose --env-file backend/.env config --quiet
docker compose --env-file backend/.env up --build
docker compose ps
```

* `migrate` runs `alembic upgrade head` once, before `api` starts.
* PostgreSQL is not published. The API is bound to `127.0.0.1:8000`; use an HTTPS reverse proxy for real deployment.
* Data lives in the `pocketwise_pgdata` volume.

## 6. Flutter against this backend

```powershell
Set-Location C:\Users\Personal\Documents\pocketwise\frontend
flutter run -d chrome --web-port=7357 --dart-define=API_BASE_URL=http://127.0.0.1:8000/api/v1
```

Physical Android phone over USB:

```powershell
adb reverse tcp:8000 tcp:8000
flutter run -d PHONE_ID --dart-define=API_BASE_URL=http://127.0.0.1:8000/api/v1
```

Emulator uses `http://10.0.2.2:8000/api/v1`. After changing a `--dart-define`, fully restart the app.
Chrome origin `http://localhost:7357` and `http://127.0.0.1:7357` are different CORS origins; both are allowed in `.env.example`.

## 7. Backup and restore (Git Bash, project root)

```bash
export PGPASSWORD=...                       # or use ~/.pgpass
bash scripts/backup_database.sh             # -> backups/pocketwise_<UTC>.dump
bash scripts/restore_database.sh backups/pocketwise_<UTC>.dump pocketwise_restore
CHECK_NOTE=Lunch CHECK_AMOUNT=350.50 bash scripts/restore_database.sh <archive> pocketwise_restore2
```

Restore only creates a **new** database (it refuses the live one). A dump alone is not proof of recovery:
compare row counts and a known `350.50` transaction in the restored copy.

## API contract summary (`/api/v1`)

| Area | Operations |
|---|---|
| Auth | `POST /auth/register` 201, `/auth/login` 200, `/auth/refresh` 200, `/auth/logout` 204 |
| Profile | `GET /users/me` 200, `PATCH /users/me` 204, `POST /users/me/password` 204 |
| Lists | `GET /categories` (`include_archived`), `/transactions`, `/budgets`, `/reminders`, `/templates`: `limit` 1-200, `offset` >= 0 -> `{items, total}` |
| Writes | `POST` 201 / `PATCH /{id}` 204 / `DELETE /{id}` 204 for transactions, budgets, reminders, templates; categories have POST and PATCH only (archive via PATCH) |

Money is a two-place decimal **string**, transaction dates are `YYYY-MM-DD`, `month_start` is day one,
`scheduled_at` is an offset-aware timestamp with a separate IANA `timezone`.
Statuses: 401 bad/expired credentials, 404 missing **or foreign** row, 409 duplicate or incompatible state, 422 malformed input.

## Security notes

* Identity comes only from the verified bearer plus a live `auth_sessions` row. Logout and password change take effect immediately.
* Ownership is enforced twice: handler predicates (`id` and `user_id`) and composite `(user_id, category_id)` foreign keys.
* Refresh tokens are opaque, stored as SHA-256 digests, rotated with a row lock, with an absolute 7-day expiry.
* The register/login/refresh/password limiter is **in-process**. With several workers use a trusted reverse proxy or shared limiter.
* Never commit `.env`, tokens, backups or real financial data.