"""Backend completeness audit: contract, schema, behaviour. Server must be running."""
import random
import sys
from decimal import Decimal

import httpx
from sqlalchemy import create_engine, inspect, text

from database import settings

BASE = "http://127.0.0.1:8000"
V1 = BASE + "/api/v1"
PW = "VivaOnly-2468!"
c = httpx.Client(timeout=30)
passed = failed = 0


def check(area, name, ok, detail=""):
    global passed, failed
    ok = bool(ok)
    if ok:
        passed += 1
    else:
        failed += 1
    line = f"{'PASS' if ok else 'FAIL'}  [{area}] {name}"
    if not ok and detail != "":
        line += f"   -> {detail}"
    print(line)


# ======================= 1. CONTRACT =======================
EXPECTED = {
    ("POST", "/api/v1/auth/register"): "201",
    ("POST", "/api/v1/auth/login"): "200",
    ("POST", "/api/v1/auth/refresh"): "200",
    ("POST", "/api/v1/auth/logout"): "204",
    ("GET", "/api/v1/users/me"): "200",
    ("PATCH", "/api/v1/users/me"): "204",
    ("POST", "/api/v1/users/me/password"): "204",
    ("GET", "/api/v1/categories"): "200",
    ("POST", "/api/v1/categories"): "201",
    ("PATCH", "/api/v1/categories/{category_id}"): "204",
}
for res, key in (("transactions", "transaction_id"), ("budgets", "budget_id"),
                 ("reminders", "reminder_id"), ("templates", "template_id")):
    EXPECTED[("GET", f"/api/v1/{res}")] = "200"
    EXPECTED[("POST", f"/api/v1/{res}")] = "201"
    EXPECTED[("PATCH", f"/api/v1/{res}/{{{key}}}")] = "204"
    EXPECTED[("DELETE", f"/api/v1/{res}/{{{key}}}")] = "204"

spec = c.get(BASE + "/openapi.json").json()
actual = {}
for path, methods in spec["paths"].items():
    if path.startswith("/api/v1"):
        for method, op in methods.items():
            if method in ("get", "post", "patch", "delete"):
                codes = [k for k in op["responses"] if k.startswith("2")]
                actual[(method.upper(), path)] = codes[0] if codes else None

check("contract", "exactly the 26 expected operations", set(actual) == set(EXPECTED),
      f"missing={sorted(set(EXPECTED) - set(actual))} extra={sorted(set(actual) - set(EXPECTED))}")
wrong = {k: (actual.get(k), v) for k, v in EXPECTED.items() if actual.get(k) != v}
check("contract", "declared success statuses match", not wrong, wrong)

schemas = spec["components"]["schemas"]


def props(name):
    return set(schemas.get(name, {}).get("properties", {}))


OUT = {
    "ProfileOutput": {"id", "full_name", "email", "reminders_enabled"},
    "TokenPair": {"access_token", "refresh_token"},
    "CategoryOutput": {"id", "name", "type", "icon_key", "color_value", "is_archived"},
    "TransactionOutput": {"id", "category_id", "amount", "transaction_date", "note"},
    "BudgetOutput": {"id", "category_id", "month_start", "limit_amount"},
    "ReminderOutput": {"id", "title", "scheduled_at", "timezone", "repeat_type", "is_enabled"},
    "TemplateOutput": {"id", "category_id", "name", "amount", "note"},
}
IN = {
    "RegisterInput": {"full_name", "email", "password"},
    "LoginInput": {"email", "password"},
    "RefreshInput": {"refresh_token"},
    "PasswordInput": {"current_password", "new_password"},
    "ProfileInput": {"full_name", "reminders_enabled"},
    "CategoryInput": {"name", "type", "icon_key", "color_value", "is_archived"},
    "TransactionInput": {"category_id", "amount", "transaction_date", "note"},
    "BudgetInput": {"category_id", "month_start", "limit_amount"},
    "ReminderInput": {"title", "scheduled_at", "timezone", "repeat_type", "is_enabled"},
    "TemplateInput": {"category_id", "name", "amount", "note"},
}
for name, keys in OUT.items():
    check("contract", f"{name} wire keys", props(name) == keys, sorted(props(name)))
for name, keys in IN.items():
    ok = props(name) == keys and schemas.get(name, {}).get("additionalProperties") is False
    check("contract", f"{name} keys + rejects unknown fields", ok, sorted(props(name)))

pages = [n for n in schemas if n.startswith("Page_")]
check("contract", "5 typed Page schemas with items + total",
      len(pages) == 5 and all(set(schemas[n]["required"]) >= {"items", "total"} for n in pages), pages)
check("contract", "money is a string on the wire",
      all(schemas[n]["properties"][f].get("type") == "string"
          for n, f in (("TransactionOutput", "amount"), ("BudgetOutput", "limit_amount"),
                       ("TemplateOutput", "amount"))))
check("contract", "color_value is an integer", schemas["CategoryOutput"]["properties"]["color_value"].get("type") == "integer")
leak = [n for n, s in schemas.items() if set(s.get("properties", {})) & {"password_hash", "user_id", "refresh_token_hash"}]
check("contract", "no private fields in any public schema", not leak, leak)

# ======================= 2. DATABASE SCHEMA =======================
engine = create_engine(settings.database_url)
insp = inspect(engine)
APP = {"users", "categories", "transactions", "budgets", "reminders", "quick_templates", "auth_sessions"}
tables = set(insp.get_table_names())
check("schema", "seven app tables + alembic_version", tables == APP | {"alembic_version"}, sorted(tables))
with engine.connect() as conn:
    rev = conn.execute(text("select version_num from alembic_version")).scalar()
check("schema", "alembic revision is 0001", rev == "0001", rev)


def ctype(table, col):
    found = next((x for x in insp.get_columns(table) if x["name"] == col), None)
    return "MISSING" if found is None else str(found["type"]).upper()


check("schema", "category color is BIGINT", "BIGINT" in ctype("categories", "color_value"))
for t, col in (("transactions", "amount"), ("budgets", "limit_amount"), ("quick_templates", "amount")):
    check("schema", f"{t}.{col} is NUMERIC(14,2)", "NUMERIC(14, 2)" in ctype(t, col), ctype(t, col))
check("schema", "transaction_date and month_start are DATE",
      ctype("transactions", "transaction_date") == "DATE" and ctype("budgets", "month_start") == "DATE")
with engine.connect() as _conn:
    tz_cols = {(r[0], r[1]) for r in _conn.execute(text("select table_name, column_name from information_schema.columns where table_schema = 'public' and data_type = 'timestamp with time zone'"))}
check("schema", "reminders.scheduled_at and session timestamps are timestamptz",
      {("reminders", "scheduled_at"), ("auth_sessions", "expires_at"), ("auth_sessions", "revoked_at")} <= tz_cols, sorted(tz_cols))


def uniques(t):
    return {u["name"] for u in insp.get_unique_constraints(t)}


def indexes(t):
    return {i["name"]: i for i in insp.get_indexes(t)}


def checks(t):
    return {x["name"] for x in insp.get_check_constraints(t)}


check("schema", "unique email", "uq_users_email" in uniques("users"))
check("schema", "unique budget owner/category/month", "uq_budgets_user_category_month" in uniques("budgets"))
check("schema", "unique (user_id,id) on categories", "uq_categories_user_id_id" in uniques("categories"))
check("schema", "unique refresh_token_hash", "uq_auth_sessions_refresh_token_hash" in uniques("auth_sessions"))
ci = indexes("categories").get("uq_categories_user_type_name_lower")
check("schema", "case-insensitive unique category name per owner/type", bool(ci and ci["unique"]))
check("schema", "transactions owner/date/id index", "ix_transactions_user_date_id" in indexes("transactions"))
for t in ("transactions", "budgets", "quick_templates"):
    ok = any(f["constrained_columns"] == ["user_id", "category_id"] and f["referred_table"] == "categories"
             and f["referred_columns"] == ["user_id", "id"] for f in insp.get_foreign_keys(t))
    check("schema", f"{t} composite owner/category FK", ok)
for t, names in {
    "transactions": {"ck_transactions_amount_range"},
    "budgets": {"ck_budgets_limit_amount_range", "ck_budgets_month_start_first_day"},
    "categories": {"ck_categories_type", "ck_categories_color_value_range"},
    "reminders": {"ck_reminders_repeat_type"},
    "users": {"ck_users_email_normalized"},
}.items():
    check("schema", f"{t} check constraints", names <= checks(t), sorted(checks(t)))


# ======================= 3. BEHAVIOUR =======================
def call(method, path, headers=None, **kw):
    return c.request(method, V1 + path, headers=headers, **kw)


def make_user(tag):
    email = f"verify.{tag}.{random.randint(10000, 99999)}@example.org"
    r = call("POST", "/auth/register", json={"full_name": f"Verify {tag}", "email": email, "password": PW})
    check("behaviour", f"register {tag} -> 201", r.status_code == 201, f"{r.status_code} {r.text[:150]}")
    if r.status_code != 201:
        return None
    r = call("POST", "/auth/login", json={"email": email, "password": PW})
    check("behaviour", f"login {tag} -> 200", r.status_code == 200, f"{r.status_code} {r.text[:150]}")
    if r.status_code != 200:
        return None
    tokens = r.json()
    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    page = call("GET", "/categories", h, params={"limit": 200, "offset": 0, "include_archived": True}).json()
    return {"email": email, "tokens": tokens, "h": h, "cats": {x["name"]: x["id"] for x in page["items"]}}


def listing(path, h, **params):
    return call("GET", path, h, params={"limit": 200, "offset": 0, **params}).json()


A = make_user("a")
B = make_user("b")

if A and B:
    cats = A["cats"]
    check("behaviour", "6 default categories", len(cats) == 6 and set(cats) == {
        "Food", "Transport", "Shopping", "Bills", "Allowance", "Salary"}, cats)

    rows = [("Allowance", "30000.00", "2026-11-01", "Monthly allowance"),
            ("Food", "8500.00", "2026-11-01", "Food spending"),
            ("Transport", "1500.00", "2026-11-01", "Bus fares"),
            ("Shopping", "2200.00", "2026-11-01", "Stationery and supplies"),
            ("Allowance", "25000.00", "2026-10-01", "Previous allowance"),
            ("Food", "7500.00", "2026-10-05", "Previous food spending")]
    codes = [call("POST", "/transactions", A["h"], json={"category_id": cats[n], "amount": a,
             "transaction_date": d, "note": note}).status_code for n, a, d, note in rows]
    check("behaviour", "6 transactions created (201)", codes == [201] * 6, codes)
    codes = [call("POST", "/budgets", A["h"], json={"category_id": cats[n], "month_start": "2026-11-01",
             "limit_amount": a}).status_code for n, a in (("Food", "10000.00"), ("Transport", "5000.00"))]
    check("behaviour", "2 budgets created (201)", codes == [201, 201], codes)
    codes = [call("POST", "/templates", A["h"], json={"category_id": cats[n], "name": nm, "amount": a,
             "note": nm}).status_code for n, nm, a in (("Food", "Lunch", "350.00"), ("Transport", "Bus fare", "100.00"))]
    check("behaviour", "2 templates created (201)", codes == [201, 201], codes)

    tx, bu = listing("/transactions", A["h"]), listing("/budgets", A["h"])
    check("behaviour", "totals 6 / 2 / 2 / 0",
          (tx["total"], bu["total"], listing("/templates", A["h"])["total"], listing("/reminders", A["h"])["total"]) == (6, 2, 2, 0))
    income_ids = {cats["Allowance"], cats["Salary"]}

    def month_totals(prefix):
        inc = exp = Decimal("0")
        for t in tx["items"]:
            if t["transaction_date"].startswith(prefix):
                if t["category_id"] in income_ids:
                    inc += Decimal(t["amount"])
                else:
                    exp += Decimal(t["amount"])
        return inc, exp

    check("behaviour", "Nov 2026: income 30000.00, expense 12200.00 (net 17800.00)",
          month_totals("2026-11") == (Decimal("30000.00"), Decimal("12200.00")))
    check("behaviour", "Oct 2026: income 25000.00, expense 7500.00",
          month_totals("2026-10") == (Decimal("25000.00"), Decimal("7500.00")))
    food_spent = sum(Decimal(t["amount"]) for t in tx["items"]
                     if t["category_id"] == cats["Food"] and t["transaction_date"].startswith("2026-11"))
    check("behaviour", "Food budget 85%", food_spent / Decimal("10000.00") == Decimal("0.85"))
    check("behaviour", "amounts are two-place strings",
          all(isinstance(t["amount"], str) and t["amount"].count(".") == 1 and len(t["amount"].split(".")[1]) == 2
              for t in tx["items"]))

    food = cats["Food"]
    base = {"category_id": food, "amount": "1.00", "transaction_date": "2026-11-02", "note": ""}
    check("behaviour", "numeric amount -> 422", call("POST", "/transactions", A["h"], json={**base, "amount": 1.5}).status_code == 422)
    check("behaviour", "350.501 -> 422", call("POST", "/transactions", A["h"], json={**base, "amount": "350.501"}).status_code == 422)
    check("behaviour", "unknown field user_id -> 422", call("POST", "/transactions", A["h"], json={**base, "user_id": 1}).status_code == 422)
    check("behaviour", "unauthenticated write -> 401", call("POST", "/transactions", json=base).status_code == 401)
    check("behaviour", "duplicate budget -> 409", call("POST", "/budgets", A["h"], json={
        "category_id": food, "month_start": "2026-11-01", "limit_amount": "1.00"}).status_code == 409)
    check("behaviour", "income-category budget -> 409", call("POST", "/budgets", A["h"], json={
        "category_id": cats["Salary"], "month_start": "2026-12-01", "limit_amount": "1.00"}).status_code == 409)
    check("behaviour", "budget not on day one -> 422", call("POST", "/budgets", A["h"], json={
        "category_id": food, "month_start": "2026-12-15", "limit_amount": "1.00"}).status_code == 422)
    cat_body = {"name": "Food", "type": "income", "icon_key": "food", "color_value": 4293357312, "is_archived": False}
    check("behaviour", "type change on used category -> 409",
          call("PATCH", f"/categories/{food}", A["h"], json=cat_body).status_code == 409)
    check("behaviour", "duplicate category name (case-insens.) -> 409", call("POST", "/categories", A["h"], json={
        **cat_body, "name": "FOOD", "type": "expense"}).status_code == 409)
    check("behaviour", "past enabled one-time reminder -> 422", call("POST", "/reminders", A["h"], json={
        "title": "x", "scheduled_at": "2000-01-01T00:00:00Z", "timezone": "Asia/Karachi",
        "repeat_type": "once", "is_enabled": True}).status_code == 422)
    check("behaviour", "reminder without UTC offset -> 422", call("POST", "/reminders", A["h"], json={
        "title": "x", "scheduled_at": "2030-01-01T00:00:00", "timezone": "Asia/Karachi",
        "repeat_type": "once", "is_enabled": True}).status_code == 422)
    check("behaviour", "future reminder -> 201", call("POST", "/reminders", A["h"], json={
        "title": "Internet bill", "scheduled_at": "2030-10-18T04:00:00Z", "timezone": "Asia/Karachi",
        "repeat_type": "once", "is_enabled": True}).status_code == 201)

    shop = cats["Shopping"]
    shop_body = {"name": "Shopping", "type": "expense", "icon_key": "shopping", "color_value": 4287837162, "is_archived": True}
    check("behaviour", "archive used category -> 204", call("PATCH", f"/categories/{shop}", A["h"], json=shop_body).status_code == 204)
    check("behaviour", "archived category new transaction -> 409", call("POST", "/transactions", A["h"], json={
        **base, "category_id": shop}).status_code == 409)
    check("behaviour", "archived hidden by default, present with include_archived",
          shop not in {x["id"] for x in listing("/categories", A["h"])["items"]}
          and shop in {x["id"] for x in listing("/categories", A["h"], include_archived=True)["items"]})

    victim = tx["items"][0]
    bcats = B["cats"]
    check("behaviour", "B cannot edit A's transaction (404)", call("PATCH", f"/transactions/{victim['id']}", B["h"], json={
        "category_id": bcats["Food"], "amount": "9.99", "transaction_date": "2026-11-01", "note": "x"}).status_code == 404)
    check("behaviour", "B cannot delete A's transaction (404)", call("DELETE", f"/transactions/{victim['id']}", B["h"]).status_code == 404)
    check("behaviour", "B cannot use A's category (404)", call("POST", "/transactions", B["h"], json={**base, "category_id": food}).status_code == 404)
    check("behaviour", "B sees none of A's data", all(listing(p, B["h"])["total"] == 0 for p in ("/transactions", "/budgets", "/templates", "/reminders")))
    still = [t for t in listing("/transactions", A["h"])["items"] if t["id"] == victim["id"]]
    check("behaviour", "A's row unchanged after B's attempts", still and still[0]["amount"] == victim["amount"])

    rf = A["tokens"]["refresh_token"]
    rot = call("POST", "/auth/refresh", json={"refresh_token": rf})
    check("behaviour", "refresh rotates (200)", rot.status_code == 200)
    check("behaviour", "old refresh replay -> 401", call("POST", "/auth/refresh", json={"refresh_token": rf}).status_code == 401)
    newh = {"Authorization": f"Bearer {rot.json()['access_token']}"}
    check("behaviour", "wrong current password -> 401", call("POST", "/users/me/password", newh, json={
        "current_password": "Wrong-Pass-123!", "new_password": "VivaOnly-9753!"}).status_code == 401)
    check("behaviour", "unchanged new password -> 422", call("POST", "/users/me/password", newh, json={
        "current_password": PW, "new_password": PW}).status_code == 422)
    check("behaviour", "password change -> 204", call("POST", "/users/me/password", newh, json={
        "current_password": PW, "new_password": "VivaOnly-9753!"}).status_code == 204)
    check("behaviour", "all old sessions revoked (401)", call("GET", "/users/me", newh).status_code == 401
          and call("GET", "/users/me", A["h"]).status_code == 401)
    check("behaviour", "old password fails, new works",
          call("POST", "/auth/login", json={"email": A["email"], "password": PW}).status_code == 401
          and call("POST", "/auth/login", json={"email": A["email"], "password": "VivaOnly-9753!"}).status_code == 200)
    check("behaviour", "B unaffected by A's password change", call("GET", "/users/me", B["h"]).status_code == 200)
    lo = call("POST", "/auth/logout", json={"refresh_token": B["tokens"]["refresh_token"]})
    check("behaviour", "logout -> 204 and token dead", lo.status_code == 204 and call("GET", "/users/me", B["h"]).status_code == 401)
else:
    print("Behaviour checks skipped: registration/login failed (see FAIL lines above).")

with engine.begin() as conn:
    conn.execute(text("DELETE FROM users WHERE email LIKE :p"), {"p": "verify.%@example.org"})

print(f"\n{passed} passed, {failed} failed")
print("BACKEND AUDIT: ALL CHECKS PASSED" if failed == 0 else "BACKEND AUDIT: FAILURES ABOVE")
sys.exit(1 if failed else 0)