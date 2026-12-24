import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import joblib
import mlflow
import mlflow.sklearn
import numpy as np
import optuna
from lightgbm import LGBMRegressor
from mlflow.models import infer_signature
from sklearn.compose import ColumnTransformer, TransformedTargetRegressor
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, r2_score, root_mean_squared_error
from sklearn.model_selection import GroupKFold, GroupShuffleSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, OrdinalEncoder, StandardScaler
from xgboost import XGBRegressor

from estate.data import CATEGORICAL, FEATURES, NUMERIC, load_listings
from estate.lineage import log_snapshot, screen, snapshot
from estate.regression import LogCatBoost


def scores(actual, predicted):
    return {
        "median_relative_error": float(np.median(abs(actual - predicted) / actual)),
        "within_20pct": float(np.mean(abs(actual - predicted) <= 0.2 * actual)),
        "mae": mean_absolute_error(actual, predicted),
        "rmse": root_mean_squared_error(actual, predicted),
        "r2": r2_score(actual, predicted),
    }


def split(frame, fraction, seed):
    groups = frame.groupby(FEATURES, dropna=False).ngroup()
    splitter = GroupShuffleSplit(n_splits=1, test_size=fraction, random_state=seed)
    first, second = next(splitter.split(frame, groups=groups))
    return frame.iloc[first], frame.iloc[second]


def cat_model(seed, depth, learning_rate):
    return LogCatBoost(
        random_seed=seed,
        depth=depth,
        learning_rate=learning_rate,
        iterations=400,
        cat_features=CATEGORICAL,
        loss_function="MAE",
        thread_count=3,
        verbose=False,
        allow_writing_files=False,
    )


def log_target(estimator):
    if isinstance(estimator, LogCatBoost):
        return estimator
    return TransformedTargetRegressor(
        regressor=estimator, func=np.log, inverse_func=np.exp
    )


def tune(fit, seed):
    groups = fit.groupby(FEATURES, dropna=False).ngroup()
    folds = list(GroupKFold(3).split(fit, groups=groups))

    def objective(trial):
        model = log_target(
            cat_model(
                seed,
                trial.suggest_int("depth", 5, 8),
                trial.suggest_float("learning_rate", 0.05, 0.18),
            )
        )
        errors = []
        for train_idx, val_idx in folds:
            train, val = fit.iloc[train_idx], fit.iloc[val_idx]
            model.fit(train[FEATURES], train.price)
            errors.append(mean_absolute_error(val.price, model.predict(val[FEATURES])))
        return float(np.mean(errors))

    study = optuna.create_study(sampler=optuna.samplers.TPESampler(seed=seed))
    study.optimize(objective, n_trials=4)
    return study


def radius_for(errors, coverage):
    rank = math.ceil((len(errors) + 1) * coverage)
    if rank > len(errors):
        raise ValueError("Calibration sample too small")
    return float(np.sort(errors)[rank - 1])


def train(data, config, output):
    frame, counts = load_listings(data, config)
    digest = hashlib.sha256(data.read_bytes()).hexdigest()
    seed = config["seed"]
    development, test = split(frame, config["test_fraction"], seed)
    fit, validation = split(
        development,
        config["validation_fraction"] / (1 - config["test_fraction"]),
        seed + 1,
    )
    selection, calibration = split(validation, 0.5, seed + 2)
    fit, quarantine = screen(fit, config)
    parts = {"training": fit, "selection": selection, "calibration": calibration, "test": test}
    manifest = snapshot(parts, quarantine, digest, counts, config, output.parent)
    x_fit = fit[FEATURES]
    if "tuning_results" in config:
        trials = config["tuning_results"]
        best = min(trials, key=lambda entry: entry["mae"])
    else:
        study = tune(fit, seed)
        trials = [{"params": t.params, "mae": t.value} for t in study.trials]
        best = min(trials, key=lambda entry: entry["mae"])
    revision = (
        os.getenv("GIT_SHA")
        or subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    )
    models = {
        "catboost": cat_model(seed, **best["params"]),
        "xgboost": XGBRegressor(
            n_estimators=350,
            max_depth=6,
            learning_rate=0.08,
            random_state=seed,
            n_jobs=3,
        ),
        "lightgbm": LGBMRegressor(
            n_estimators=350,
            learning_rate=0.06,
            random_state=seed,
            n_jobs=3,
            verbosity=-1,
        ),
        "linear": LinearRegression(),
        "random_forest": RandomForestRegressor(
            n_estimators=config["forest_trees"],
            min_samples_leaf=5,
            n_jobs=2,
            random_state=seed,
        ),
        "gradient_boosting": HistGradientBoostingRegressor(
            max_iter=100, random_state=seed
        ),
    }
    experiment = mlflow.set_experiment("emsi-real-estate")
    results = {}
    for name, estimator in models.items():
        if name == "gradient_boosting":
            encoder = OrdinalEncoder(
                handle_unknown="use_encoded_value", unknown_value=-1, max_categories=255
            )
            estimator.set_params(
                categorical_features=[False] * len(NUMERIC) + [True] * len(CATEGORICAL)
            )
        else:
            encoder = OneHotEncoder(
                handle_unknown="infrequent_if_exist", min_frequency=15
            )
        preprocess = ColumnTransformer(
            [
                (
                    "numeric",
                    make_pipeline(SimpleImputer(strategy="median"), StandardScaler()),
                    NUMERIC,
                ),
                ("categorical", encoder, CATEGORICAL),
            ],
            sparse_threshold=1.0,
        )
        pipeline = make_pipeline(preprocess, estimator)
        if name == "catboost":
            pipeline = estimator
        elif name in ("xgboost", "lightgbm"):
            pipeline = log_target(pipeline)
        with mlflow.start_run(run_name=name) as run:
            log_snapshot(manifest, parts, data)
            mlflow.set_tag("mlflow.source.git.commit", revision)
            mlflow.log_dict(estimator.get_params(), "parameters.json")
            if name == "catboost":
                mlflow.log_params(best["params"])
                if "tuning_results" not in config:
                    mlflow.log_metric("cv_mae", best["mae"])
                else:
                    mlflow.set_tag("tuning", "reused historical trials")
                mlflow.log_dict(trials, "tuning.json")
            pipeline.fit(x_fit, fit.price)
            validation_scores = scores(
                selection.price, pipeline.predict(selection[FEATURES]).clip(0)
            )
            results[name] = (validation_scores, pipeline, run.info.run_id)
            mlflow.log_params({"model": name, "dataset_sha256": digest, **{k:v for k,v in config.items() if k != "tuning_results"}})
            mlflow.log_metrics(
                {f"selection_{key}": value for key, value in validation_scores.items()}
            )
    winner = min(results, key=lambda name: results[name][0]["mae"])
    comparison = {}
    for name, (validation_scores, pipeline, run_id) in results.items():
        predictions = pipeline.predict(test[FEATURES]).clip(0)
        test_scores = scores(test.price, predictions)
        comparison[name] = {
            "selection": validation_scores,
            "test": test_scores,
            "run_id": run_id,
        }
        with mlflow.start_run(run_id=run_id):
            mlflow.log_metrics(
                {f"test_{key}": value for key, value in test_scores.items()}
            )
            mlflow.set_tag("selected", str(name == winner).lower())

    _, model, run_id = results[winner]
    calibration_prices = model.predict(calibration[FEATURES]).clip(0)
    errors = np.abs(calibration.price - calibration_prices)
    radius = radius_for(errors, config["coverage"])
    bands = [500000, 1000000, 2000000]
    buckets = np.digitize(calibration_prices, bands)
    radii = [
        radius_for(errors[buckets == i], config["coverage"])
        if (buckets == i).sum() >= 50
        else radius
        for i in range(len(bands) + 1)
    ]
    test_prices = model.predict(test[FEATURES]).clip(0)
    intervals = np.take(radii, np.digitize(test_prices, bands))
    unit_price = fit.price / fit.surface
    city_median = unit_price.groupby(fit.city).median()
    reference = test.surface * test.city.map(city_median).fillna(unit_price.median())
    signed_error = test.price - model.predict(test[FEATURES]).clip(0)
    segments = (
        test.assign(error=signed_error.abs())
        .groupby("city")["error"]
        .agg(count="size", mae="mean")
        .query("count >= 20")
        .sort_values("count", ascending=False)
        .reset_index()
        .to_dict("records")
    )
    baseline = {
        **{key: float(fit[key].median()) for key in NUMERIC},
        **{key: str(fit[key].mode().iloc[0]) for key in CATEGORICAL},
    }
    report = {
        "dataset_version": manifest["version"],
        "experiment_id": experiment.experiment_id,
        "git_sha": revision,
        "baseline_scores": scores(test.price, reference),
        "missing_age_scores": scores(
            test.price, model.predict(test[FEATURES].assign(age="")).clip(0)
        ),
        "price_bands": bands,
        "radii": radii,
        "dataset_sha256": digest,
        "rows": counts,
        "model": winner,
        "version": run_id,
        "models": comparison,
        "city_segments": segments,
        "radius_mad": radius,
        "target_coverage": config["coverage"],
        "test_coverage": float(signed_error.abs().le(intervals).mean()),
        "split_rows": {
            "fit": len(fit),
            "selection": len(selection),
            "calibration": len(calibration),
            "test": len(test),
        },
    }
    with mlflow.start_run(run_id=run_id):
        mlflow.log_dict(config, "train.json")
        mlflow.log_dict(counts, "data_quality.json")
        mlflow.log_metric("test_coverage", report["test_coverage"])
        model_info = mlflow.sklearn.log_model(
            model,
            name="pipeline",
            signature=infer_signature(x_fit, model.predict(x_fit)),
        )
        report["mlflow_model_uri"] = model_info.model_uri
        version = mlflow.register_model(model_info.model_uri, "MarocAppartements")
        report["registry_version"] = version.version
        mlflow.log_dict(report, "evaluation.json")
        mlflow.MlflowClient().set_registered_model_alias(
            "MarocAppartements", "challenger", version.version
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        joblib.dump(
            {
                "model": model,
                "report": report,
                "baseline": baseline,
                "districts": fit.groupby("city").district.unique().map(list).to_dict(),
                "cities": set(fit.city),
                "surface_bounds": list(fit.surface.quantile([0.01, 0.99])),
            },
            temporary_path,
        )
        os.replace(temporary_path, output)
    finally:
        temporary_path.unlink(missing_ok=True)
    print(json.dumps(report, indent=2))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path("data/raw/Appartements.csv"))
    parser.add_argument("--config", type=Path, default=Path("configs/train.json"))
    parser.add_argument("--output", type=Path, default=Path("runtime/candidate.joblib"))
    args = parser.parse_args()
    mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:5005"))
    train(args.data, json.loads(args.config.read_text(encoding="utf-8")), args.output)


if __name__ == "__main__":
    main()

