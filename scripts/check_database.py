"""Exercise a migrated disposable PostgreSQL database in CI."""
import os
import secrets
from uuid import uuid4

from fastapi.testclient import TestClient
from estate.api import app


def main():
    if not os.environ["DATABASE_URL"].endswith("/postgres"):
        raise RuntimeError("Use the isolated CI database")
    email = f"{uuid4().hex}@example.com"
    password = secrets.token_urlsafe(16) + "a1"
    os.environ.update(AUTH_SECRET=secrets.token_hex(32), AUTH_DEV_MODE="true")
    with TestClient(app) as client:
        credentials = {"email": email, "password": password}
        result = client.post("/auth/register", json=credentials).raise_for_status()
        client.post("/auth/verify-email", json={"email": email, "code": result.json()["dev_code"]}).raise_for_status()
        client.post("/auth/login", json=credentials).raise_for_status()
        client.get("/history").raise_for_status()
        client.post("/auth/refresh").raise_for_status()
        assert client.get("/admin/users").status_code == 403
        client.post("/auth/logout").raise_for_status()
        assert client.get("/history").status_code == 401


if __name__ == "__main__":
    main()
