"""Entraîne Linear Regression, Random Forest et Gradient Boosting.

Les hyperparamètres sont choisis par validation croisée sur l'entraînement
(MAE). Le jeu de test n'intervient qu'une fois, pour le tableau final.
"""

import json
from pathlib import Path

import joblib
import pandas as pd
from sklearn.ensemble import GradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, r2_score, root_mean_squared_error
from sklearn.model_selection import GridSearchCV, cross_val_score
from sklearn.pipeline import Pipeline

from preprocessing import build_preprocessor, clean_frame, load_raw, split_frame

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
RESULTS = ROOT / "results"


def regression_scores(actual, predicted) -> dict:
    return {
        "MAE": float(mean_absolute_error(actual, predicted)),
        "RMSE": float(root_mean_squared_error(actual, predicted)),
        "R2": float(r2_score(actual, predicted)),
    }


def fit_models(x_train, y_train):
    linear = Pipeline([
        ("preprocess", build_preprocessor(scale_numeric=True)),
        ("model", LinearRegression()),
    ])
    linear_cv = -cross_val_score(
        linear, x_train, y_train, cv=5, scoring="neg_mean_absolute_error", n_jobs=-1
    )
    linear.fit(x_train, y_train)

    forest = GridSearchCV(
        Pipeline([
            ("preprocess", build_preprocessor(scale_numeric=False)),
            ("model", RandomForestRegressor(random_state=42, n_jobs=-1)),
        ]),
        param_grid={
            "model__n_estimators": [150, 300],
            "model__max_depth": [8, 16],
            "model__min_samples_leaf": [2, 5],
        },
        scoring="neg_mean_absolute_error",
        cv=5,
        n_jobs=-1,
    )
    forest.fit(x_train, y_train)

    boosting = GridSearchCV(
        Pipeline([
            ("preprocess", build_preprocessor(scale_numeric=False)),
            ("model", GradientBoostingRegressor(random_state=42)),
        ]),
        param_grid={
            "model__n_estimators": [150, 250],
            "model__learning_rate": [0.05, 0.1],
            "model__max_depth": [2, 3],
        },
        scoring="neg_mean_absolute_error",
        cv=5,
        n_jobs=-1,
    )
    boosting.fit(x_train, y_train)
    return {
        "Linear Regression": {"estimator": linear, "cv_mae": linear_cv},
        "Random Forest": {"estimator": forest.best_estimator_, "cv_mae": -forest.cv_results_["mean_test_score"][forest.best_index_], "params": forest.best_params_},
        "Gradient Boosting": {"estimator": boosting.best_estimator_, "cv_mae": -boosting.cv_results_["mean_test_score"][boosting.best_index_], "params": boosting.best_params_},
    }


def train():
    frame, counts = clean_frame(load_raw())
    x_train, x_test, y_train, y_test = split_frame(frame)
    fitted = fit_models(x_train, y_train)
    MODELS.mkdir(parents=True, exist_ok=True)
    RESULTS.mkdir(parents=True, exist_ok=True)

    rows = []
    predictions = pd.DataFrame({"y_true": y_test.to_numpy(), "Neighborhood": x_test["Neighborhood"].to_numpy()})
    summary = {"rows": counts, "train_rows": int(len(x_train)), "test_rows": int(len(x_test)), "models": {}}
    for name, item in fitted.items():
        estimator = item["estimator"]
        predicted = estimator.predict(x_test)
        scores = regression_scores(y_test, predicted)
        cv_mae = item["cv_mae"]
        cv_mean = float(cv_mae.mean()) if hasattr(cv_mae, "mean") else float(cv_mae)
        rows.append({"Modèle": name, "MAE": scores["MAE"], "RMSE": scores["RMSE"], "R2": scores["R2"], "CV_MAE": cv_mean})
        predictions[name] = predicted
        joblib.dump(estimator, MODELS / f"{name.lower().replace(' ', '_')}.joblib")
        summary["models"][name] = {"test": scores, "cv_mae": cv_mean, "params": item.get("params", {})}

    # Le choix se fait sur la MAE de validation croisée, pas sur le test.
    winner = min(summary["models"], key=lambda name: summary["models"][name]["cv_mae"])
    summary["selected_model"] = winner
    summary["selection_rule"] = "Plus faible MAE moyenne en validation croisée sur l'entraînement."
    pd.DataFrame(rows).to_csv(RESULTS / "metrics.csv", index=False)
    predictions.to_csv(RESULTS / "test_predictions.csv", index=False)
    (RESULTS / "training_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(pd.DataFrame(rows).to_string(index=False))
    print(f"Modèle retenu (CV MAE) : {winner}")
    return summary


if __name__ == "__main__":
    train()
