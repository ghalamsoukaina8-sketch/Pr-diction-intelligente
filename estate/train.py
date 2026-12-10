import argparse
import hashlib
import json
import math
import os
import tempfile
from pathlib import Path

import joblib
import mlflow
import mlflow.sklearn
import numpy as np
from mlflow.models import infer_signature
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, r2_score, root_mean_squared_error
from sklearn.model_selection import GroupShuffleSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, OrdinalEncoder, StandardScaler

from estate.data import CATEGORICAL, FEATURES, NUMERIC, load_listings


def scores(actual, predicted):
    return {
        "mae": mean_absolute_error(actual, predicted),
        "rmse": root_mean_squared_error(actual, predicted),
        "r2": r2_score(actual, predicted),
    }


def split(frame, fraction, seed):
    groups = frame.groupby(FEATURES, dropna=False).ngroup()
    splitter = GroupShuffleSplit(n_splits=1, test_size=fraction, random_state=seed)
    first, second = next(splitter.split(frame, groups=groups))
    return frame.iloc[first], frame.iloc[second]


def train(data, config, output):
    frame, counts = load_listings(data, config)
    digest = hashlib.sha256(data.read_bytes()).hexdigest()
    seed = config["seed"]
    development, test = split(frame, config["test_fraction"], seed)
    fit, validation = split(development, config["validation_fraction"] / (1 - config["test_fraction"]), seed + 1)
    selection, calibration = split(validation, 0.5, seed + 2)
    x_fit = fit[FEATURES]
    models = {
        "linear": LinearRegression(),
        "random_forest": RandomForestRegressor(
            n_estimators=config["forest_trees"], min_samples_leaf=5, n_jobs=2, random_state=seed
        ),
        "gradient_boosting": HistGradientBoostingRegressor(max_iter=100, random_state=seed),
    }
    mlflow.set_experiment("emsi-real-estate")
    results = {}
    for name, estimator in models.items():
        if name == "gradient_boosting":
            encoder = OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=-1, max_categories=255)
            estimator.set_params(categorical_features=[False] * len(NUMERIC) + [True] * len(CATEGORICAL))
        else:
            encoder = OneHotEncoder(handle_unknown="infrequent_if_exist", min_frequency=15)
        preprocess = ColumnTransformer([
            ("numeric", make_pipeline(SimpleImputer(strategy="median"), StandardScaler()), NUMERIC),
            ("categorical", encoder, CATEGORICAL),
        ], sparse_threshold=1.0)
        pipeline = make_pipeline(preprocess, estimator)
        with mlflow.start_run(run_name=name) as run:
            pipeline.fit(x_fit, fit.price)
            validation_scores = scores(selection.price, pipeline.predict(selection[FEATURES]).clip(0))
            results[name] = (validation_scores, pipeline, run.info.run_id)
            mlflow.log_params({"model": name, "dataset_sha256": digest, **config})
            mlflow.log_metrics({f"selection_{key}": value for key, value in validation_scores.items()})
    winner = min(results, key=lambda name: results[name][0]["mae"])
    comparison = {}
    for name, (validation_scores, pipeline, run_id) in results.items():
        predictions = pipeline.predict(test[FEATURES]).clip(0)
        test_scores = scores(test.price, predictions)
        comparison[name] = {"selection": validation_scores, "test": test_scores, "run_id": run_id}
        with mlflow.start_run(run_id=run_id):
            mlflow.log_metrics({f"test_{key}": value for key, value in test_scores.items()})
            mlflow.set_tag("selected", str(name == winner).lower())

    _, model, run_id = results[winner]
    residuals = np.sort(np.abs(calibration.price - model.predict(calibration[FEATURES]).clip(0)))
    rank = math.ceil((len(residuals) + 1) * config["coverage"])
    if rank > len(residuals):
        raise ValueError("Calibration dataset is too small for the requested coverage")
    radius = float(residuals[rank - 1])
    signed_error = test.price - model.predict(test[FEATURES]).clip(0)
    segments = (
        test.assign(error=signed_error.abs()).groupby("city")["error"]
        .agg(count="size", mae="mean").query("count >= 20").sort_values("count", ascending=False)
        .reset_index().to_dict("records")
    )
    baseline = {
        **{key: float(fit[key].median()) for key in NUMERIC},
        **{key: str(fit[key].mode().iloc[0]) for key in CATEGORICAL},
    }
    report = {
        "dataset_sha256": digest, "rows": counts, "model": winner, "version": run_id,
        "models": comparison, "city_segments": segments, "radius_mad": radius,
        "target_coverage": config["coverage"], "test_coverage": float(signed_error.abs().le(radius).mean()),
        "split_rows": dict(fit=len(fit), selection=len(selection), calibration=len(calibration), test=len(test)),
    }
    with mlflow.start_run(run_id=run_id):
        mlflow.log_dict(report, "evaluation.json")
        mlflow.log_metric("test_coverage", report["test_coverage"])
        model_info = mlflow.sklearn.log_model(
            model, name="pipeline", signature=infer_signature(x_fit, model.predict(x_fit))
        )
    report["mlflow_model_uri"] = model_info.model_uri
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        joblib.dump({
            "model": model, "report": report, "baseline": baseline,
            "cities": set(fit.city), "surface_bounds": list(fit.surface.quantile([0.01, 0.99])),
        }, temporary_path)
        os.replace(temporary_path, output)
    finally:
        temporary_path.unlink(missing_ok=True)
    print(json.dumps(report, indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path("data/raw/Appartements.csv"))
    parser.add_argument("--config", type=Path, default=Path("configs/train.json"))
    parser.add_argument("--output", type=Path, default=Path("runtime/model.joblib"))
    args = parser.parse_args()
    mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI", "http://localhost:5000"))
    train(args.data, json.loads(args.config.read_text(encoding="utf-8")), args.output)


if __name__ == "__main__":
    main()
