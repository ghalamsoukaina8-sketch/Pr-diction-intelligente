import sqlite3

from fastapi.testclient import TestClient

from estate.api import app
from estate.db import database


def test_admin_statistics_requires_admin(client, create_user):
    create_user(email="not-admin@example.com")
    assert client.get("/admin/statistics").status_code == 403


def test_admin_statistics_full_estimates_models_and_ranking(
    client, app_env, fake_model, create_user, create_admin
):
    user = create_user(email="stats-user@example.com")
    happy = client.post(
        "/prices/predict",
        json={"city": "fès", "district": "", "surface": 80, "bedrooms": 2, "bathrooms": 1, "age": ""},
    )
    assert happy.status_code == 200
    with database() as connection:
        connection.execute(
            """INSERT INTO estimates (
                   user_id, timestamp, city, district, surface, bedrooms, bathrooms, age,
                   estimate, range_low, range_high, model_version, warnings
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                user["id"],
                "2026-01-10T10:00:00.000000Z",
                "casablanca",
                "maarif",
                100,
                3,
                2,
                "",
                800000,
                750000,
                850000,
                "test-run",
                "[]",
            ),
        )
        connection.execute(
            """INSERT INTO estimates (
                   user_id, timestamp, city, district, surface, bedrooms, bathrooms, age,
                   estimate, range_low, range_high, model_version, warnings
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                user["id"],
                "2026-01-12T12:00:00.000000Z",
                "fès",
                "",
                60,
                2,
                1,
                "",
                600000,
                550000,
                650000,
                "old-version",
                "[]",
            ),
        )
        connection.execute(
            """INSERT INTO estimates (
                   user_id, timestamp, city, district, surface, bedrooms, bathrooms, age,
                   estimate, range_low, range_high, model_version, warnings
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                user["id"],
                "2026-01-13T09:00:00.000000Z",
                "rabat",
                "agdal",
                90,
                2,
                2,
                "",
                None,
                None,
                None,
                "test-run",
                "[]",
            ),
        )

    admin_user, admin_password = create_admin()
    admin_client = TestClient(app)
    assert admin_client.post(
        "/auth/login", json={"email": admin_user["email"], "password": admin_password}
    ).status_code == 200
    outcome = admin_client.get("/admin/statistics")
    assert outcome.status_code == 200, outcome.text
    body = outcome.json()

    users = body["users"]
    assert users["total"] == 2
    assert users["verified"] == 2
    assert users["active"] == 2
    assert users["admins"] == 1

    estimates = body["estimates"]
    assert estimates["total"] == 3
    assert estimates["min_mad"] == 500000
    assert estimates["max_mad"] == 800000
    assert estimates["mean_mad"] == round((500000 + 800000 + 600000) / 3, 2)
    assert estimates["median_mad"] == 600000
    assert estimates["mean_surface"] == round((80 + 100 + 60) / 3, 2)
    assert estimates["mean_price_per_m2"] == round(
        (500000 / 80 + 800000 / 100 + 600000 / 60) / 3, 2
    )
    assert estimates["mean_range_half_width_mad"] == round((25000 + 50000 + 50000) / 3, 2)
    assert len(estimates["by_day"]) == 30

    by_city = {item["label"]: item for item in estimates["by_city"]}
    assert by_city["fès"]["count"] == 2
    assert by_city["fès"]["mean_mad"] == 550000
    assert by_city["fès"]["median_mad"] == 550000
    assert by_city["fès"]["share_pct"] == round(2 / 3 * 100, 2)
    assert by_city["casablanca"]["count"] == 1
    assert by_city["casablanca"]["mean_mad"] == 800000
    assert by_city["casablanca"]["mean_price_per_m2"] == 8000

    by_version = {item["label"]: item for item in estimates["by_model_version"]}
    assert by_version["test-run"]["count"] == 2
    assert by_version["old-version"]["count"] == 1

    models = body["models"]
    assert models["ready"] is True
    assert models["model"] == "gradient_boosting"
    assert models["model_label"] == "Gradient boosting"
    assert models["coverage_status"] == "Conforme"
    assert models["radius_mad"] == 25000
    assert [item["name"] for item in models["ranking"]] == ["gradient_boosting", "linear"]
    best, other = models["ranking"]
    assert (best["rank"], best["selection_rank"]) == (1, 1)
    assert best["selected"] is True
    assert best["quality"] == "Acceptable"
    assert best["test_mae"] == 26000
    assert (other["rank"], other["selection_rank"]) == (2, 2)
    assert other["selected"] is False
    assert other["quality"] == "Faible"

    segments = {item["city"]: item for item in models["city_segments"]}
    assert segments["fès"]["rank"] == 1
    assert segments["fès"]["quality"] == "Bon"
    assert segments["casablanca"]["rank"] == 2
    assert segments["casablanca"]["quality"] == "À surveiller"

    with sqlite3.connect(app_env / "app.db") as connection:
        actions = [
            row[0]
            for row in connection.execute(
                "SELECT action FROM audit_logs WHERE action = 'admin.statistics.view'"
            ).fetchall()
        ]
    assert actions == ["admin.statistics.view"]


def test_admin_statistics_handles_missing_model(client, app_env, monkeypatch, tmp_path, create_admin):
    monkeypatch.setenv("MODEL_PATH", str(tmp_path / "missing.joblib"))
    admin_user, admin_password = create_admin()
    admin_client = TestClient(app)
    assert admin_client.post(
        "/auth/login", json={"email": admin_user["email"], "password": admin_password}
    ).status_code == 200
    outcome = admin_client.get("/admin/statistics")
    assert outcome.status_code == 200, outcome.text
    body = outcome.json()
    assert body["estimates"]["total"] == 0
    assert body["estimates"]["mean_mad"] is None
    assert body["models"]["ready"] is False
    assert body["models"]["ranking"] == []
    assert "Entraînez" in body["models"]["error"]
