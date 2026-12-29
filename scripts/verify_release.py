"""Back up the release database, restore to a temporary DB and test predictions there."""
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import numpy as np
import psycopg
from fastapi.testclient import TestClient

from estate.api import app
from estate.db import pg_pool
from scripts.release import configure


def verify():
    configure()
    url = os.environ["DATABASE_URL"]
    clone = "verify_" + uuid4().hex
    command = ["docker", "compose", "--env-file", "runtime/release.env", "-f",
               "compose.db.yaml", "exec", "-T", "postgres"]
    backup = Path("runtime") / datetime.now().strftime("estate-%Y%m%d-%H%M%S.dump")
    with backup.open("xb") as file:
        subprocess.run([*command, "pg_dump", "-U", "estate", "-Fc", "estate"], stdout=file, check=True)
    with psycopg.connect(url, autocommit=True) as db:
        db.execute("CREATE DATABASE " + clone)
        try:
            with backup.open("rb") as file:
                subprocess.run([*command, "pg_restore", "-U", "estate", "-d", clone,
                                "--exit-on-error"], stdin=file, check=True)
            os.environ["DATABASE_URL"] = url.rsplit("/", 1)[0] + "/" + clone
            with TestClient(app) as client:
                credentials = dict(email=os.environ["ADMIN_EMAIL"], password=os.environ["ADMIN_PASSWORD"])
                client.post("/auth/login", json=credentials).raise_for_status()
                before = client.get("/history").raise_for_status().json()["total"]

                def predict(i):
                    start = perf_counter()
                    sample = dict(city="Casablanca", district="Maarif", surface=75+i, bedrooms=2, bathrooms=1)
                    result = client.post("/prices/predict", json=sample).raise_for_status().json()
                    assert result["range_mad"][0] <= result["price_mad"] <= result["range_mad"][1]
                    return (perf_counter() - start) * 1000

                with ThreadPoolExecutor(4) as pool:
                    durations = list(pool.map(predict, range(40)))
                assert client.get("/history").json()["total"] == before + 40
                client.get("/admin/statistics").raise_for_status()
                print("Backup", backup, "p50/p95 ms", np.percentile(durations, [50, 95]))
        finally:
            pg_pool(os.environ["DATABASE_URL"]).close()
            db.execute("DROP DATABASE " + clone)


if __name__ == "__main__":
    verify()
