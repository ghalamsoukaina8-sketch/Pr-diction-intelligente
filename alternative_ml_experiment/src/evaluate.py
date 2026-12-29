"""Graphiques de comparaison. N'ajuste aucun modèle et ne relit pas le jeu d'entraînement."""

import json
from pathlib import Path

import joblib
import matplotlib.pyplot as plt
import pandas as pd
import seaborn as sns

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
MODELS = ROOT / "models"


def evaluate():
    metrics = pd.read_csv(RESULTS / "metrics.csv")
    predictions = pd.read_csv(RESULTS / "test_predictions.csv")
    summary = json.loads((RESULTS / "training_summary.json").read_text(encoding="utf-8"))
    winner = summary["selected_model"]
    sns.set_theme(style="whitegrid")
    _comparison(metrics)
    _predictions(predictions, winner)
    _residuals(predictions, winner)
    _importance(winner)
    error = (predictions["y_true"] - predictions[winner]).abs()
    by_area = predictions.assign(abs_error=error)
    print(metrics.to_string(index=False))
    print(f"Erreur absolue médiane ({winner}) : {error.median():.0f} USD")
    print(f"Erreur absolue moyenne ({winner}) : {error.mean():.0f} USD")
    print(by_area.groupby(pd.qcut(by_area["y_true"], 4), observed=True)["abs_error"].mean().to_string())


def _comparison(metrics):
    fig, axes = plt.subplots(1, 3, figsize=(12, 4))
    for ax, metric, title in zip(axes, ["MAE", "RMSE", "R2"], ["MAE (USD)", "RMSE (USD)", "R²"]):
        sns.barplot(data=metrics, x="Modèle", y=metric, ax=ax, color="#2f5d8c")
        ax.set_title(title)
        ax.tick_params(axis="x", rotation=20)
        ax.set_xlabel("")
    fig.suptitle("Performances sur le même jeu de test")
    fig.tight_layout()
    fig.savefig(RESULTS / "comparison.png", dpi=120)
    plt.close(fig)


def _predictions(predictions, winner):
    fig, ax = plt.subplots(figsize=(6, 6))
    ax.scatter(predictions["y_true"], predictions[winner], s=16, alpha=0.4, color="#2f5d8c")
    limit = max(predictions["y_true"].max(), predictions[winner].max())
    ax.plot([0, limit], [0, limit], color="#b85c38", linestyle="--")
    ax.set_xlabel("Prix réel (USD)")
    ax.set_ylabel("Prix prédit (USD)")
    ax.set_title(f"Réel contre prédit · {winner}")
    fig.tight_layout()
    fig.savefig(RESULTS / "predictions.png", dpi=120)
    plt.close(fig)


def _residuals(predictions, winner):
    residual = predictions["y_true"] - predictions[winner]
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ax.scatter(predictions[winner], residual, s=16, alpha=0.4, color="#2f5d8c")
    ax.axhline(0, color="#b85c38", linestyle="--")
    ax.set_xlabel("Prix prédit (USD)")
    ax.set_ylabel("Résidu (réel − prédit)")
    ax.set_title(f"Analyse des erreurs · {winner}")
    fig.tight_layout()
    fig.savefig(RESULTS / "residuals.png", dpi=120)
    plt.close(fig)


def _importance(winner):
    if winner == "Linear Regression":
        return
    pipeline = joblib.load(MODELS / f"{winner.lower().replace(' ', '_')}.joblib")
    names = pipeline.named_steps["preprocess"].get_feature_names_out()
    values = pipeline.named_steps["model"].feature_importances_
    table = (
        pd.DataFrame({"feature": names, "importance": values})
        .sort_values("importance", ascending=False)
        .head(15)
    )
    table.to_csv(RESULTS / "feature_importance.csv", index=False)
    fig, ax = plt.subplots(figsize=(8, 5.5))
    sns.barplot(data=table, y="feature", x="importance", ax=ax, color="#2f5d8c")
    ax.set_title(f"Importance des variables · {winner}")
    ax.set_xlabel("Importance")
    ax.set_ylabel("")
    fig.tight_layout()
    fig.savefig(RESULTS / "feature_importance.png", dpi=120)
    plt.close(fig)


if __name__ == "__main__":
    evaluate()
