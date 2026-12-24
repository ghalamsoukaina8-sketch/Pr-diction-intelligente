import sqlite3

import pandas as pd
import pytest

from estate.db import init_db
from estate.train import radius_for, split


def test_grouped_split_keeps_duplicate_features_together():
    df = pd.DataFrame([dict(city="fès", district="", age="", bedrooms=2, bathrooms=1,
                            surface=area, price=price)
                       for area in range(50, 80) for price in (500000, 550000)])
    left, right = split(df, .2, 42)
    assert set(left.surface).isdisjoint(right.surface)
    assert len(left) + len(right) == len(df)


def test_calibration():
    assert radius_for(list(range(1, 20)), .9) == 18
    with pytest.raises(ValueError):
        radius_for([10], .9)


def test_legacy_upgrade_preserves_estimates(app_env):
    with sqlite3.connect(app_env / "app.db") as db:
        db.execute("CREATE TABLE estimates (id INTEGER PRIMARY KEY, timestamp TEXT, city TEXT, surface REAL, estimate REAL, model_version TEXT)")
        db.execute("INSERT INTO estimates (estimate) VALUES (500000)")
    init_db()
    init_db()
    with sqlite3.connect(app_env / "app.db") as db:
        assert db.execute("SELECT estimate, user_id FROM estimates").fetchall() == [(500000, None)]


def test_readiness_and_trace(client, fake_model):
    assert client.get("/live").status_code == 200
    assert client.get("/ready").headers["X-Request-ID"]
    assert client.get("/locations").status_code == 401


def test_login_throttle(client):
    payload = {"email": "missing@example.com", "password": "invalid"}
    for _ in range(10):
        assert client.post("/auth/login", json=payload).status_code == 401
    assert client.post("/auth/login", json=payload).status_code == 429


def test_manual_registration_requires_admin(client, monkeypatch, create_admin):
    monkeypatch.setenv("AUTH_DEV_MODE", "false")
    monkeypatch.setenv("ADMIN_APPROVAL", "true")
    credentials = {"email": "pending@example.com", "password": "NewAccount123"}
    response = client.post("/auth/register", json=credentials)
    assert response.status_code == 201 and response.json()["manual"]
    assert "dev_code" not in response.json()
    assert client.post("/auth/login", json=credentials).status_code == 403
    admin, password = create_admin()
    client.post("/auth/login", json={"email": admin["email"], "password": password}).raise_for_status()
    user = client.get("/admin/users?search=pending").json()["items"][0]
    client.patch(f"/admin/users/{user['id']}", json={"is_verified": True}).raise_for_status()
    client.post("/auth/logout")
    assert client.post("/auth/login", json=credentials).status_code == 200


def test_profile_recovery_and_one_use_code(client, create_user, monkeypatch):
    user = create_user()
    client.patch("/auth/profile", json={"full_name": "Nouvel utilisateur"}).raise_for_status()
    assert client.get("/auth/me").json()["user"]["full_name"] == "Nouvel utilisateur"
    codes = []
    monkeypatch.setattr("estate.accounts.email_mode", lambda: "smtp")
    monkeypatch.setattr("estate.accounts.send_verification_code", lambda email, code: codes.append(code))
    client.post("/auth/forgot-password", json={"email": user["email"]}).raise_for_status()
    payload = {"email": user["email"], "password": "NewAccount123", "code": codes[0]}
    client.post("/auth/reset-password", json=payload).raise_for_status()
    assert client.post("/auth/reset-password", json=payload).status_code == 400
    assert client.get("/history").status_code == 401
    del payload["code"]
    client.post("/auth/login", json=payload).raise_for_status()
