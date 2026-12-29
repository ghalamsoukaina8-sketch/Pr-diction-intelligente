import joblib
import pytest
from fastapi.testclient import TestClient
from sklearn.dummy import DummyRegressor

from estate.api import app
from estate.db import database, utc_now
from estate.auth import hash_password, public_user


@pytest.fixture(autouse=True)
def fast_auth_settings(monkeypatch):
    monkeypatch.setenv("BCRYPT_ROUNDS", "4")
    monkeypatch.setenv("AUTH_DEV_MODE", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-secret")
    monkeypatch.setenv("AUTH_ACCESS_MINUTES", "15")
    monkeypatch.setenv("AUTH_REFRESH_DAYS", "7")
    for name in (
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USER",
        "SMTP_PASSWORD",
        "SMTP_FROM",
        "SMTP_FROM_NAME",
        "SMTP_TLS",
        "SMTP_SECURITY",
        "SMTP_TIMEOUT",
        "SMTP_CA_FILE",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def app_env(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_DB", str(tmp_path / "app.db"))
    monkeypatch.delenv("ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    return tmp_path


@pytest.fixture
def client(app_env):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def fake_model(monkeypatch, tmp_path):
    sample = dict(city="fès", district="", surface=80, bedrooms=2, bathrooms=1, age="")
    model = DummyRegressor(strategy="constant", constant=500000).fit([[0]], [0])
    model_path = tmp_path / "model.joblib"
    joblib.dump(
        {
            "model": model,
            "report": {
                "version": "test-run",
                "radius_mad": 25000,
                "model": "gradient_boosting",
                "target_coverage": 0.9,
                "test_coverage": 0.9,
                "rows": {"raw": 100, "usable": 80, "excluded": 20},
                "split_rows": {"fit": 40, "selection": 15, "calibration": 15, "test": 10},
                "models": {
                    "linear": {
                        "selection": {"mae": 30000, "rmse": 40000, "r2": 0.20},
                        "test": {"mae": 32000, "rmse": 42000, "r2": 0.18},
                        "run_id": "run-linear",
                    },
                    "gradient_boosting": {
                        "selection": {"mae": 25000, "rmse": 35000, "r2": 0.55},
                        "test": {"mae": 26000, "rmse": 36000, "r2": 0.52},
                        "run_id": "test-run",
                    },
                },
                "city_segments": [
                    {"city": "fès", "count": 10, "mae": 20000},
                    {"city": "casablanca", "count": 12, "mae": 40000},
                ],
            },
            "cities": {"fès"},
            "baseline": sample,
            "surface_bounds": [20, 200],
        },
        model_path,
    )
    monkeypatch.setenv("MODEL_PATH", str(model_path))
    return sample


@pytest.fixture
def create_user(client):
    def _create(email="user@example.com", password="Password123", full_name="Test User", verify=True, login=True):
        response = client.post(
            "/auth/register",
            json={"full_name": full_name, "email": email, "password": password},
        )
        assert response.status_code == 201, response.text
        body = response.json()
        if not verify:
            return body
        code = body["dev_code"]
        verified = client.post("/auth/verify-email", json={"email": email, "code": code})
        assert verified.status_code == 200, verified.text
        if not login:
            return body
        logged = client.post("/auth/login", json={"email": email, "password": password})
        assert logged.status_code == 200, logged.text
        return logged.json()["user"]

    return _create


@pytest.fixture
def create_admin(app_env):
    def _create(email="admin@example.com", password="AdminPass123"):
        now = utc_now()
        with database() as connection:
            cursor = connection.execute(
                """INSERT INTO users (email, full_name, password_hash, role, is_verified, is_active, created_at, verified_at)
                   VALUES (?, ?, ?, 'admin', 1, 1, ?, ?)""",
                (email, "Admin User", hash_password(password), now, now),
            )
            row = connection.execute("SELECT * FROM users WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return public_user(row), password

    return _create
