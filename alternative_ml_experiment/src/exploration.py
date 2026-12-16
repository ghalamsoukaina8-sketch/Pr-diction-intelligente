"""Exploration du jeu brut Ames Housing. Aucune transformation n'est apprise ici."""

from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd
import seaborn as sns

from download_data import DESTINATION, describe_raw

ROOT = Path(__file__).resolve().parents[1]
FIGURES = ROOT / "results" / "eda"
FOCUS = [
    "SalePrice", "Gr Liv Area", "Lot Area", "Overall Qual", "Overall Cond",
    "Year Built", "Full Bath", "Half Bath", "Bedroom AbvGr", "TotRms AbvGrd",
    "Garage Cars", "Total Bsmt SF", "Neighborhood", "Bldg Type",
]


def explore(path: Path = DESTINATION) -> pd.DataFrame:
    frame = describe_raw(path)
    FIGURES.mkdir(parents=True, exist_ok=True)
    print("\nTypes :")
    print(frame.dtypes.value_counts().to_string())
    print(f"\nDoublons exacts : {int(frame.duplicated().sum())}")
    missing = frame.isna().sum()
    missing = missing[missing > 0].sort_values(ascending=False)
    print("\nValeurs manquantes (colonnes concernées) :")
    print(missing.to_string())
    print("\nStatistiques des variables suivies :")
    present = [column for column in FOCUS if column in frame.columns]
    print(frame[present].describe(include="all").transpose().to_string())

    sns.set_theme(style="whitegrid")
    _histogram(frame["SalePrice"], "Prix de vente (USD)", "Distribution des prix", FIGURES / "price_distribution.png")
    _histogram(frame["Gr Liv Area"], "Surface habitable hors sol (pieds carrés)", "Distribution des surfaces", FIGURES / "surface_distribution.png")
    _missing_bar(missing.head(20), FIGURES / "missing_values.png")
    _correlation(frame, FIGURES / "correlation.png")
    _surface_price(frame, FIGURES / "surface_vs_price.png")
    frame[present].describe(include="all").transpose().to_csv(FIGURES / "focus_describe.csv")
    missing.to_csv(FIGURES / "missing_counts.csv", header=["missing"])
    return frame


def _histogram(series, xlabel, title, path):
    fig, ax = plt.subplots(figsize=(8, 4.5))
    sns.histplot(series.dropna(), bins=40, ax=ax, color="#2f5d8c")
    ax.set_title(title)
    ax.set_xlabel(xlabel)
    ax.set_ylabel("Nombre de ventes")
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def _missing_bar(missing, path):
    fig, ax = plt.subplots(figsize=(8, 5))
    missing.sort_values().plot.barh(ax=ax, color="#b85c38")
    ax.set_title("Valeurs manquantes les plus fréquentes")
    ax.set_xlabel("Lignes manquantes")
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def _correlation(frame, path):
    numeric = frame.select_dtypes("number")
    # SalePrice en dernier pour lire la dernière ligne de la carte.
    ordered = [column for column in numeric.columns if column != "SalePrice"] + ["SalePrice"]
    corr = numeric[ordered].corr(numeric_only=True)
    fig, ax = plt.subplots(figsize=(12, 10))
    sns.heatmap(corr, ax=ax, cmap="vlag", center=0, square=True, cbar_kws={"shrink": 0.7})
    ax.set_title("Corrélations entre variables numériques")
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)
    corr["SalePrice"].drop("SalePrice").sort_values(key=lambda s: s.abs(), ascending=False).head(15).to_csv(
        FIGURES / "price_correlations.csv", header=["correlation_with_SalePrice"]
    )


def _surface_price(frame, path):
    fig, ax = plt.subplots(figsize=(8, 4.5))
    ax.scatter(frame["Gr Liv Area"], frame["SalePrice"], s=12, alpha=0.35, color="#2f5d8c")
    ax.axvline(4000, color="#b85c38", linestyle="--", label="Seuil De Cock : 4 000 pi²")
    ax.set_xlabel("Surface habitable (pi²)")
    ax.set_ylabel("Prix (USD)")
    ax.set_title("Surface et prix : les très grandes maisons s'écartent du nuage")
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


if __name__ == "__main__":
    explore()
