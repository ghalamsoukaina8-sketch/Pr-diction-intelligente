import sqlite3

import numpy as np
import pytest
from fastapi.testclient import TestClient

from estate.api import app
from estate.data import parse_price


@pytest.mark.parametrize(("raw", "expected"), [("1\u202f160\u202f000 DH", 1160000), ("100,50 DH", 100.5)])
def test_price_parsing(raw, expected):
    assert parse_price(raw) == expected


def test_unspecified_price():
    assert np.isnan(parse_price("PRIX NON SPÉCIFIÉ"))


def test_invalid_input(client, create_user):
    create_user()
    response = client.post("/prices/predict", json={"city": "Fès", "surface": -1})
    assert response.status_code == 422


def test_model_not_ready(client, monkeypatch, tmp_path):
    monkeypatch.setenv("MODEL_PATH", str(tmp_path / "missing.joblib"))
    assert client.get("/health").status_code == 503


def test_unauthenticated_prediction_is_rejected(client, fake_model):
    sample = dict(city="fès", district="", surface=80, bedrooms=2, bathrooms=1, age="")
    response = client.post("/prices/predict", json=sample)
    assert response.status_code == 401


def test_prediction_contract_and_history(client, app_env, fake_model, create_user):
    user = create_user()
    assert client.get("/health").json()["version"] == "test-run"
    assert client.get("/models/metrics").json()["radius_mad"] == 25000
    sample = dict(fake_model, city=" FÈS ")
    response = client.post("/prices/predict", json=sample)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["range_mad"] == [475000, 525000]
    assert body["warnings"] == []
    assert body["price_mad"] == 500000
    history = client.get("/history").json()
    assert history["total"] == 1
    assert history["items"][0]["city"] == "fès"
    with sqlite3.connect(app_env / "app.db") as db:
        row = db.execute("SELECT city, estimate, user_id FROM estimates").fetchone()
    assert row == ("fès", 500000, user["id"])
