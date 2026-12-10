import sqlite3

import joblib
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sklearn.dummy import DummyRegressor

from estate.api import app
from estate.data import FEATURES, parse_price


@pytest.mark.parametrize(("raw", "expected"), [("1\u202f160\u202f000 DH", 1160000), ("100,50 DH", 100.5)])
def test_price_parsing(raw, expected):
    assert parse_price(raw) == expected


def test_unspecified_price():
    assert np.isnan(parse_price("PRIX NON SPÉCIFIÉ"))


def test_invalid_input():
    response = TestClient(app).post("/prices/predict", json={"city": "Fès", "surface": -1})
    assert response.status_code == 422


def test_model_not_ready(monkeypatch, tmp_path):
    monkeypatch.setenv("MODEL_PATH", str(tmp_path / "missing.joblib"))
    assert TestClient(app).get("/health").status_code == 503


def test_prediction_contract_and_history(monkeypatch, tmp_path):
    model_path = tmp_path / "model.joblib"
    history = tmp_path / "history.db"
    sample = dict(city="fès", district="", surface=80, bedrooms=2, bathrooms=1, age="")
    model = DummyRegressor(strategy="constant", constant=500000).fit([[0] * len(FEATURES)], [0])
    joblib.dump({
        "model": model, "report": {"version": "test-run", "radius_mad": 25000},
        "cities": {"fès"}, "baseline": sample, "surface_bounds": [20, 200],
    }, model_path)
    monkeypatch.setenv("MODEL_PATH", str(model_path))
    monkeypatch.setenv("HISTORY_DB", str(history))
    client = TestClient(app)
    assert client.get("/health").json()["version"] == "test-run"
    assert client.get("/models/metrics").json()["radius_mad"] == 25000
    response = client.post("/prices/predict", json={**sample, "city": " FÈS "})
    assert response.status_code == 200
    assert response.json()["range_mad"] == [475000, 525000]
    assert response.json()["warnings"] == []
    with sqlite3.connect(history) as db:
        assert db.execute("SELECT city, estimate FROM estimates").fetchone() == ("fès", 500000)
