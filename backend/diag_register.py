import traceback
from fastapi.testclient import TestClient
from main import app

with TestClient(app) as client:
    try:
        r = client.post("/api/v1/auth/register", json={"full_name": "Diag", "email": "diag.user@example.org", "password": "VivaOnly-2468!"})
        print("STATUS", r.status_code)
    except Exception:
        traceback.print_exc()