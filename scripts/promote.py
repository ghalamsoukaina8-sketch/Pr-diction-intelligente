"""Promote a locally trained bundle after checking its registered run."""
import argparse
import os
import shutil
from pathlib import Path

import joblib
import mlflow


def promote(candidate):
    report = joblib.load(candidate)["report"]
    scores = report["models"][report["model"]]["test"]
    if not scores["mae"] < report["baseline_scores"]["mae"]:
        raise ValueError("Candidate does not beat the city median baseline")
    if abs(report["target_coverage"] - report["test_coverage"]) > .05:
        raise ValueError("Coverage outside tolerance")
    client = mlflow.MlflowClient(tracking_uri=os.getenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:5005"))
    name = "MarocAppartements"
    version = client.get_model_version(name, str(report["registry_version"]))
    run = client.get_run(report["version"])
    if version.run_id != run.info.run_id or run.info.status != "FINISHED":
        raise ValueError("Missing or incomplete registered run")
    if run.data.params["dataset_sha256"] != report["dataset_sha256"]:
        raise ValueError("Dataset mismatch")
    target = Path("runtime/release.joblib")
    archive = target.parent / "versions"
    archive.mkdir(exist_ok=True)
    shutil.copyfile(candidate, archive / (report["version"] + ".joblib"))
    temp = target.with_suffix(".tmp")
    shutil.copyfile(candidate, temp)
    client.set_registered_model_alias(name, "champion", version.version)
    os.replace(temp, target)
    print(report["version"], scores)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("candidate", type=Path, nargs="?", default=Path("runtime/candidate.joblib"))
    promote(parser.parse_args().candidate)
