import sqlite3

from fastapi.testclient import TestClient

from estate.api import app


def test_history_requires_authentication(client):
    assert client.get("/history").status_code == 401
    assert client.delete("/history/1").status_code == 401


def test_history_isolation_and_audit(client, app_env, fake_model, create_user):
    user_a = create_user(email="a@example.com")
    sample = dict(city="fès", district="", surface=80, bedrooms=2, bathrooms=1, age="")
    predicted = client.post("/prices/predict", json=sample)
    assert predicted.status_code == 200, predicted.text
    estimate_id = predicted.json()["id"]

    history = client.get("/history").json()
    assert history["total"] == 1
    item = history["items"][0]
    assert item["id"] == estimate_id
    assert item["city"] == "fès"
    assert item["bedrooms"] == 2
    assert item["bathrooms"] == 1
    assert item["range_mad"] == [475000, 525000]
    assert item["warnings"] == []

    other = TestClient(app)
    registered = other.post(
        "/auth/register",
        json={"full_name": "Other", "email": "b@example.com", "password": "Password123"},
    )
    code = registered.json()["dev_code"]
    assert other.post(
        "/auth/verify-email", json={"email": "b@example.com", "code": code}
    ).status_code == 200
    assert other.post(
        "/auth/login", json={"email": "b@example.com", "password": "Password123"}
    ).status_code == 200

    assert other.get("/history").json()["total"] == 0
    denied = other.delete(f"/history/{estimate_id}")
    assert denied.status_code == 404
    assert client.get("/history").json()["total"] == 1

    deleted = client.delete(f"/history/{estimate_id}")
    assert deleted.status_code == 200
    assert client.get("/history").json()["total"] == 0

    with sqlite3.connect(app_env / "app.db") as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            "SELECT actor_email, status, metadata FROM audit_logs WHERE action = 'history.delete' ORDER BY id"
        ).fetchall()
        prediction_rows = connection.execute(
            "SELECT actor_email, entity_type, entity_id, metadata FROM audit_logs WHERE action = 'prediction.create'"
        ).fetchall()
    assert [(row["actor_email"], row["status"]) for row in rows] == [
        ("b@example.com", "denied"),
        ("a@example.com", "success"),
    ]
    assert "not_owner" in rows[0]["metadata"]
    assert len(prediction_rows) == 1
    assert prediction_rows[0]["actor_email"] == "a@example.com"
    assert prediction_rows[0]["entity_id"] == str(estimate_id)
    assert "price_mad" in prediction_rows[0]["metadata"]


def test_admin_view_filter_and_delete_estimates(client, app_env, fake_model, create_user, create_admin):
    create_user(email="owner@example.com")
    sample = dict(city="fès", district="maarif", surface=80, bedrooms=2, bathrooms=1, age="")
    predicted = client.post("/prices/predict", json=sample)
    assert predicted.status_code == 200
    estimate_id = predicted.json()["id"]

    admin_user, admin_password = create_admin()
    admin_client = TestClient(app)
    assert admin_client.post(
        "/auth/login", json={"email": admin_user["email"], "password": admin_password}
    ).status_code == 200

    all_estimates = admin_client.get("/admin/estimates")
    assert all_estimates.status_code == 200
    body = all_estimates.json()
    assert body["total"] == 1
    assert body["items"][0]["user_email"] == "owner@example.com"
    assert body["items"][0]["price_mad"] == 500000

    filtered = admin_client.get("/admin/estimates", params={"email": "owner", "city": "fès"})
    assert filtered.json()["total"] == 1
    empty = admin_client.get("/admin/estimates", params={"city": "casablanca"})
    assert empty.json()["total"] == 0

    deleted = admin_client.delete(f"/admin/estimates/{estimate_id}")
    assert deleted.status_code == 200
    assert client.get("/history").json()["total"] == 0
    assert admin_client.delete(f"/admin/estimates/{estimate_id}").status_code == 404

    with sqlite3.connect(app_env / "app.db") as connection:
        rows = connection.execute(
            "SELECT status, metadata FROM audit_logs WHERE action = 'admin.estimate.delete' ORDER BY id"
        ).fetchall()
    assert [row[0] for row in rows] == ["success", "failure"]
    assert "owner@example.com" in rows[0][1]


def test_regular_user_cannot_use_admin_endpoints(client, create_user):
    create_user(email="simple@example.com")
    assert client.get("/admin/users").status_code == 403
    assert client.get("/admin/estimates").status_code == 403
    assert client.get("/admin/stats").status_code == 403
    assert client.get("/admin/audit").status_code == 403
    assert client.get("/admin/audit/export.csv").status_code == 403
    assert client.delete("/admin/estimates/1").status_code == 403
