"""Live smoke test against a running server."""
import random
import sys

import httpx

BASE = "http://127.0.0.1:8000"
V1 = BASE + "/api/v1"
PW = "VivaOnly-2468!"
email = f"smoke.{random.randint(1000, 99999)}@example.org"
c = httpx.Client(timeout=20)
fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += 0 if ok else 1
    print(f"{'PASS' if ok else 'FAIL'}  {name}: got {got!r}, expected {want!r}")


def post(path, body, headers=None):
    return c.post(V1 + path, json=body, headers=headers)


spec = c.get(BASE + "/openapi.json").json()
ops = [(m, p) for p, ms in spec["paths"].items() if p.startswith("/api/v1")
       for m in ms if m in {"get", "post", "patch", "delete"}]
check("openapi business operations", len(ops), 26)
check("no /reports routes", any("/reports" in p for _, p in ops), False)
check("no DELETE /categories", any(m == "delete" and "/categories" in p for m, p in ops), False)
check("unauthenticated /users/me", c.get(V1 + "/users/me").status_code, 401)

check("register", post("/auth/register", {"full_name": "Smoke Test", "email": email, "password": PW}).status_code, 201)
check("duplicate (case-insensitive)", post("/auth/register", {"full_name": "X", "email": email.upper(), "password": PW}).status_code, 409)
check("wrong password", post("/auth/login", {"email": email, "password": "Wrong-Pass-123!"}).status_code, 401)
check("short password 422", post("/auth/register", {"full_name": "X", "email": "a@example.org", "password": "short"}).status_code, 422)

login = post("/auth/login", {"email": email, "password": PW})
check("login", login.status_code, 200)
pair = login.json()
check("login keys", sorted(pair), ["access_token", "refresh_token"])
auth = {"Authorization": f"Bearer {pair['access_token']}"}

me = c.get(V1 + "/users/me", headers=auth).json()
check("profile keys", sorted(me), ["email", "full_name", "id", "reminders_enabled"])

cats = c.get(V1 + "/categories", params={"limit": 200, "offset": 0, "include_archived": True}, headers=auth).json()
check("default categories total", cats["total"], 6)
food = next(x["id"] for x in cats["items"] if x["name"] == "Food")


def txn(amount):
    return {"category_id": food, "amount": amount, "transaction_date": "2026-11-01", "note": "Lunch"}


check("create transaction", post("/transactions", txn("350.50"), auth).status_code, 201)
check("numeric amount rejected", post("/transactions", txn(350.50), auth).status_code, 422)
check("350.501 rejected", post("/transactions", txn("350.501"), auth).status_code, 422)
rows = c.get(V1 + "/transactions", params={"limit": 200, "offset": 0}, headers=auth).json()
check("transactions total", rows["total"], 1)
check("amount is a 2-place string", rows["items"][0]["amount"], "350.50")

budget = {"category_id": food, "month_start": "2026-11-01", "limit_amount": "10000.00"}
check("create budget", post("/budgets", budget, auth).status_code, 201)
check("duplicate budget", post("/budgets", budget, auth).status_code, 409)

rot = post("/auth/refresh", {"refresh_token": pair["refresh_token"]})
check("refresh", rot.status_code, 200)
check("refresh replay", post("/auth/refresh", {"refresh_token": pair["refresh_token"]}).status_code, 401)
new = rot.json()
new_auth = {"Authorization": f"Bearer {new['access_token']}"}
check("new access token works", c.get(V1 + "/users/me", headers=new_auth).status_code, 200)
check("logout (newest refresh)", post("/auth/logout", {"refresh_token": new["refresh_token"]}).status_code, 204)
check("access after logout", c.get(V1 + "/users/me", headers=new_auth).status_code, 401)
check("logout again is idempotent", post("/auth/logout", {"refresh_token": new["refresh_token"]}).status_code, 204)

print("\nALL PASSED" if fails == 0 else f"\n{fails} CHECK(S) FAILED")
sys.exit(1 if fails else 0)