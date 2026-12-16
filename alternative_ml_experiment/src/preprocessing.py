"""Nettoyage déterministe, puis transformations apprises seulement sur l'entraînement.

Le remplacement des absences structurelles (pas de garage) suit le dictionnaire
de De Cock : ce n'est pas une statistique. Médiane, mode, encodage et
standardisation sont ajustés dans un Pipeline, donc uniquement sur le train.
"""

from pathlib import Path

import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from download_data import DESTINATION

TARGET = "SalePrice"
# Seuil publié par De Cock (2011) : au-delà, quelques ventes partielles
# déforment fortement une régression linéaire. Ce n'est pas un quantile estimé.
MAX_LIVING_AREA = 4000
NUMERIC = [
    "Lot Frontage", "Lot Area", "Overall Qual", "Overall Cond", "Year Built",
    "Year Remod/Add", "Mas Vnr Area", "Total Bsmt SF", "Gr Liv Area",
    "Full Bath", "Half Bath", "Bedroom AbvGr", "TotRms AbvGrd", "Fireplaces",
    "Garage Cars", "Garage Area",
]
CATEGORICAL = [
    "Neighborhood", "Bldg Type", "House Style", "Kitchen Qual",
    "Exter Qual", "Central Air", "Garage Type",
]
FEATURES = NUMERIC + CATEGORICAL


def load_raw(path: Path = DESTINATION) -> pd.DataFrame:
    return pd.read_csv(path, sep="\t")


def clean_frame(frame: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Filtres fixes, avant le split. Aucune moyenne n'est calculée ici."""
    data = frame.copy()
    raw_count = len(data)
    data = data.drop_duplicates()
    duplicate_count = raw_count - len(data)
    data = data.dropna(subset=[TARGET, "Gr Liv Area"])
    data = data.loc[data["Gr Liv Area"] <= MAX_LIVING_AREA].copy()
    for column in CATEGORICAL:
        # NA du dictionnaire = modalité « absent » (ex. pas de garage), pas une valeur inconnue.
        data[column] = data[column].fillna("Absent").astype(str).str.strip()
    data = data[FEATURES + [TARGET]].copy()
    counts = {
        "raw": raw_count,
        "duplicates_removed": duplicate_count,
        "kept": len(data),
        "excluded": raw_count - len(data),
    }
    return data, counts


def split_frame(frame: pd.DataFrame, seed: int = 42):
    """80 % entraînement, 20 % test. Le test ne sert pas à ajuster les transformations."""
    return train_test_split(frame[FEATURES], frame[TARGET], test_size=0.2, random_state=seed)


def build_preprocessor(scale_numeric: bool) -> ColumnTransformer:
    """scale_numeric=True pour la régression linéaire. Les arbres n'en ont pas besoin."""
    numeric_steps = [("imputer", SimpleImputer(strategy="median"))]
    if scale_numeric:
        # La standardisation met les surfaces et les années sur une échelle comparable.
        numeric_steps.append(("scaler", StandardScaler()))
    numeric = Pipeline(numeric_steps)
    categorical = Pipeline([
        ("imputer", SimpleImputer(strategy="most_frequent")),
        ("encoder", OneHotEncoder(handle_unknown="ignore", sparse_output=False)),
    ])
    return ColumnTransformer([
        ("numeric", numeric, NUMERIC),
        ("categorical", categorical, CATEGORICAL),
    ])
