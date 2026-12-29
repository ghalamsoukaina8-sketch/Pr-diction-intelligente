import re
from pathlib import Path

import pandas as pd

SOURCE_COLUMNS = {
    "Prix": "price", "Ville": "city", "Secteur": "district",
    "Surface habitable": "surface", "NB Chambres": "bedrooms",
    "NB Salles de Bain": "bathrooms", "Age du bien": "age",
}
NUMERIC = ["surface", "bedrooms", "bathrooms"]
CATEGORICAL = ["city", "district", "age"]
FEATURES = NUMERIC + CATEGORICAL


def normalize(value):
    return " ".join((value or "").lower().split())


def parse_price(value):
    value = re.sub(r"\s+", "", str(value)).removesuffix("DH")
    if not re.fullmatch(r"[0-9]+(?:[.,][0-9]{1,2})?", value):
        return float("nan")
    return float(value.replace(",", "."))


def load_listings(path: Path, config):
    frame = pd.read_csv(path, encoding="utf-8-sig", dtype=str, keep_default_na=False)
    raw_count = len(frame)
    frame = frame.loc[frame["Type"].eq("Appartements, à vendre"), list(SOURCE_COLUMNS)]
    frame = frame.rename(columns=SOURCE_COLUMNS)
    for column in CATEGORICAL:
        frame[column] = frame[column].map(normalize)
    for column in NUMERIC:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["price"] = frame["price"].map(parse_price)
    frame = frame.loc[
        frame.price.between(config["min_price"], config["max_price"])
        & frame.surface.between(config["min_surface"], config["max_surface"])
        & frame.city.ne("")
    ].copy()
    for column in ["bedrooms", "bathrooms"]:
        values = frame[column]
        frame[column] = values.where(values.between(0, 20) & values.mod(1).eq(0))
    frame = frame.drop_duplicates()
    frame.index = (frame.index + 1).rename("source_record")
    return frame, {"raw": raw_count, "usable": len(frame), "excluded": raw_count - len(frame)}
