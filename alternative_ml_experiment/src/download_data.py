"""Télécharge le jeu Ames Housing, distinct du CSV Avito de Bilal.

Source : Dean De Cock, Journal of Statistics Education, 2011.
Fichier officiel tabulaire, ventes résidentielles à Ames (Iowa, États-Unis),
2006-2010. L'INRIA (scikit-learn MOOC) indique ce jeu comme domaine public,
à citer : De Cock, D. (2011).
"""

from pathlib import Path
from urllib.request import urlopen

import pandas as pd

SOURCE_URL = "https://jse.amstat.org/v19n3/decock/AmesHousing.txt"
ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / "data" / "raw" / "AmesHousing.txt"


def download(url: str = SOURCE_URL, destination: Path = DESTINATION) -> Path:
    """Enregistre le fichier brut tel quel. Le fichier déjà présent n'est pas réécrit."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.exists():
        with urlopen(url, timeout=60) as response:
            destination.write_bytes(response.read())
    return destination


def describe_raw(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(path, sep="\t")
    print(f"Fichier : {path}")
    print(f"Lignes : {len(frame)}")
    print(f"Colonnes : {frame.shape[1]}")
    print(f"Cible présente : {'SalePrice' in frame.columns}")
    return frame


if __name__ == "__main__":
    describe_raw(download())
