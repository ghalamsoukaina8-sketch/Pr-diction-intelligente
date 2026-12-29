import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from urllib.request import urlopen

DATASETS = {
    "apartments": (
        "https://raw.githubusercontent.com/WailBouhadda/Apartment-Price-Prediction---Data-Mining/"
        "e90f1db17279ec86bfc12c416ecd625d502025ff/Appartements.csv",
        Path("data/raw/Appartements.csv"),
        "6dc090c198b3a03de1d82a89590af2203913141bc57c9831c51c8c224b0bbde2",
    ),
    "boundaries": (
        "https://www.geoboundaries.org/data/snapshots/"
        "1c423398df24ddf6e730b116567d2181c9782778d0459c3f3b76ca2f9f12b6bc/"
        "gbOpen/MAR/ADM1/geoBoundaries-MAR-ADM1_simplified.geojson",
        Path("data/reference/morocco-adm1.geojson"),
        "d42678e1cb44e773058c47cf9d840707f42ed57aff59ffbab5ff8d39c50088c7",
    ),
}


def verify(path, expected):
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch: {path}")


def download(name):
    url, destination, digest = DATASETS[name]
    if destination.exists():
        verify(destination, digest)
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
            candidate = Path(temporary) / destination.name
            with urlopen(url, timeout=60) as response, candidate.open("wb") as output:
                shutil.copyfileobj(response, output)
            verify(candidate, digest)
            candidate.rename(destination)
    if name == "boundaries":
        data = json.loads(destination.read_bytes())
        if data["type"] != "FeatureCollection" or len(data["features"]) != 12:
            raise ValueError("Expected 12 boundary features")
    print(f"Verified {destination}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--with-boundaries", action="store_true")
    args = parser.parse_args()
    download("apartments")
    if args.with_boundaries:
        download("boundaries")
