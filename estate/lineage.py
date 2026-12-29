"""Versioned, replayable training inputs. Record numbers exclude the CSV header."""
import hashlib
import json

import mlflow
import pandas as pd


def screen(frame, config):
    unit = frame.price / frame.surface
    reason = pd.Series("", index=frame.index)
    reason.loc[unit < config.get("min_unit_price", 1000)] = "low_unit_price"
    reason.loc[unit > config.get("max_unit_price", 50000)] = "high_unit_price"
    reason.loc[frame.price == 9999999] = "possible_placeholder"
    flagged = reason.ne("")
    clean = frame.loc[~flagged]
    if clean.empty:
        raise ValueError("No training rows after price screening")
    return clean, frame.loc[flagged].assign(reason=reason[flagged])


def sha(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(parts, quarantine, digest, counts, config, root):
    files = {name: df.to_csv(lineterminator="\n").encode()
             for name, df in {**parts, "quarantine": quarantine}.items()}
    manifest = {
        "policy": "unit-price-v1 (fit only), placeholder 9999999",
        "raw_sha256": digest, "counts": counts,
        "filters": {k: v for k, v in config.items() if k.startswith(("min_", "max_"))},
        "rows": {k: len(v) for k, v in parts.items()},
        "quarantine": quarantine.reason.value_counts().to_dict(),
        "sha256": {name: sha(content) for name, content in files.items()},
    }
    manifest["version"] = sha(json.dumps(manifest, sort_keys=True).encode())
    folder = root / "datasets" / manifest["version"]
    folder.mkdir(parents=True, exist_ok=True)
    outputs = {k + ".csv": v for k, v in files.items()}
    outputs["manifest.json"] = json.dumps(manifest, sort_keys=True, indent=2).encode()
    for name, data in outputs.items():
        path = folder / name
        if path.exists():
            if path.read_bytes() != data:
                raise ValueError(f"Dataset snapshot changed: {path}")
        else:
            with path.open("xb") as stream:
                stream.write(data)
    return manifest


def log_snapshot(manifest, parts, data):
    mlflow.set_tag("dataset_version", manifest["version"])
    mlflow.log_dict(manifest, "dataset/manifest.json")
    mlflow.log_metric("quarantined_rows", sum(manifest["quarantine"].values()))
    for name, frame in parts.items():
        dataset = mlflow.data.from_pandas(
            frame.reset_index(), source=data.resolve().as_uri(),
            targets="price", name="apartments_" + name,
            digest=manifest["sha256"][name][:32],
        )
        mlflow.log_input(dataset, context=name)
