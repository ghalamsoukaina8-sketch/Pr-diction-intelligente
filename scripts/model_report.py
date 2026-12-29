"""Reproduce the active holdout metrics and log aggregate diagnostics to MLflow."""
import hashlib
import json
from pathlib import Path

import joblib
import mlflow
import numpy as np
from matplotlib.figure import Figure

from estate.data import FEATURES, load_listings
from estate.db import database
from estate.train import scores, split
from scripts.release import configure


def compare_surfaces(reference, observed):
    """Return total variation distance by training decile after 100 observations."""
    if len(observed) < 100:
        return {"samples": len(observed), "status": "insufficient_data"}
    bins = np.unique(np.quantile(reference, np.arange(.1, 1, .1)))

    def frequencies(values):
        return np.bincount(np.digitize(values, bins), minlength=len(bins) + 1) / len(values)

    distance = float(np.abs(frequencies(reference) - frequencies(observed)).sum() / 2)
    return {"samples": len(observed), "surface_total_variation": distance,
            "status": "review" if distance > .2 else "ok"}


def main():
    configure()
    active = joblib.load("runtime/release.joblib")
    report = active["report"]
    run_id = report["version"]
    client = mlflow.MlflowClient()
    config = mlflow.artifacts.load_dict(f"runs:/{run_id}/train.json")
    path = Path("data/raw/Appartements.csv")
    if hashlib.sha256(path.read_bytes()).hexdigest() != report["dataset_sha256"]:
        raise ValueError("Dataset differs from the selected run")
    data, _ = load_listings(path, config)
    development, test = split(data, config["test_fraction"], config["seed"])
    fit, _ = split(development, config["validation_fraction"] / (1 - config["test_fraction"]), config["seed"] + 1)
    predicted = active["model"].predict(test[FEATURES]).clip(0)
    actual = test.price.to_numpy()
    metrics = scores(actual, predicted)
    recorded = report["models"][report["model"]]["test"]
    if not np.isclose(metrics["mae"], recorded["mae"]):
        raise ValueError("Serving model failed holdout reproduction")
    figure = Figure(figsize=(12, 5), layout="constrained")
    scatter, histogram = figure.subplots(1, 2)
    scatter.scatter(actual, predicted, alpha=.2, s=6)
    scatter.plot([actual.min(), actual.max()], [actual.min(), actual.max()], color="black")
    scatter.set(xscale="log", yscale="log", xlabel="Annonce (MAD)", ylabel="Estimation (MAD)")
    errors = np.abs(predicted - actual) / actual * 100
    histogram.hist(np.minimum(errors, 100), bins=25)
    histogram.set(xlabel="Erreur absolue (%) · dernière classe incluant ≥ 100 %", ylabel="Annonces")
    client.log_figure(run_id, figure, "diagnostics/holdout.png")
    if report["model"] == "catboost":
        client.log_dict(run_id, dict(zip(FEATURES, active["model"].feature_importances_.tolist())),
                        "diagnostics/feature_importance.json")
    with database() as db:
        rows = db.execute("SELECT surface FROM estimates WHERE model_version=? ORDER BY id DESC LIMIT 1000",
                          (run_id,)).fetchall()
    drift = compare_surfaces(fit.surface, [r["surface"] for r in rows])
    client.log_dict(run_id, drift, "diagnostics/latest_surfaces.json")
    print(json.dumps({"holdout": metrics, "drift": drift}, indent=2))


if __name__ == "__main__":
    main()

