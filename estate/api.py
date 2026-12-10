import os
import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path

import joblib
import pandas as pd
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from estate.data import FEATURES, normalize

app = FastAPI(title="Estimation immobilière Maroc", version="0.1.0")


class Apartment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    city: str = Field(min_length=1, max_length=100)
    district: str = Field(default="", max_length=100)
    surface: float = Field(gt=0, le=10000)
    bedrooms: int = Field(ge=0, le=20)
    bathrooms: int = Field(ge=0, le=20)
    age: str = Field(default="", max_length=100)

    @field_validator("city", "district", "age")
    @classmethod
    def normalize_category(cls, value):
        return normalize(value)


@lru_cache
def load_model(path):
    return joblib.load(path)


def bundle():
    path = Path(os.getenv("MODEL_PATH", "runtime/model.joblib"))
    try:
        return load_model(path)
    except FileNotFoundError as exc:
        raise HTTPException(503, "Entraînez le modèle avant de lancer l’estimation.") from exc


@app.get("/health")
def health():
    active = bundle()
    return {"status": "ok", "version": active["report"]["version"]}


@app.get("/models/metrics")
def metrics():
    return bundle()["report"]


@app.post("/prices/predict")
def predict(apartment: Apartment):
    active = bundle()
    values = apartment.model_dump()
    rows = [values, *[{**values, feature: active["baseline"][feature]} for feature in FEATURES]]
    predictions = active["model"].predict(pd.DataFrame(rows, columns=FEATURES)).clip(0)
    price = float(predictions[0])
    radius = active["report"]["radius_mad"]
    low, high = active["surface_bounds"]
    warnings = []
    if apartment.city not in active["cities"]:
        warnings.append("Ville absente du jeu d’apprentissage.")
    if not low <= apartment.surface <= high:
        warnings.append("Surface atypique dans le jeu d’apprentissage.")
    version = active["report"]["version"]
    path = Path(os.getenv("HISTORY_DB", "runtime/history.db"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS estimates (
            id INTEGER PRIMARY KEY, timestamp TEXT DEFAULT CURRENT_TIMESTAMP,
            city TEXT, surface REAL, estimate REAL, model_version TEXT
        )""")
        cursor = db.execute(
            "INSERT INTO estimates (city, surface, estimate, model_version) VALUES (?, ?, ?, ?)",
            (apartment.city, apartment.surface, price, version),
        )
    return {
        "id": cursor.lastrowid, "price_mad": round(price),
        "range_mad": [round(max(0, price - radius)), round(price + radius)],
        "factors_mad": {feature: round(price - float(other)) for feature, other in zip(FEATURES, predictions[1:])},
        "model_version": version, "warnings": warnings,
    }
