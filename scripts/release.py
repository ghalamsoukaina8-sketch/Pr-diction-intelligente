"""Start the Windows application, PostgreSQL and the persistent MLflow server."""
import os
import json
import secrets
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from urllib.request import urlopen

from dotenv import load_dotenv

RUNTIME = Path("runtime")
ENV = RUNTIME / "release.env"
PYTHON = sys.executable


def configure():
    RUNTIME.mkdir(exist_ok=True)
    if not ENV.exists():
        with ENV.open("x") as file:
            file.write(f"POSTGRES_PASSWORD={secrets.token_hex(24)}\n")
            file.write(f"AUTH_SECRET={secrets.token_hex(48)}\n")
            file.write(f"ADMIN_EMAIL=admin@example.com\nADMIN_PASSWORD={secrets.token_urlsafe(18)}a1\n")
    if "GRAFANA_PASSWORD=" not in ENV.read_text():
        with ENV.open("a") as file:
            file.write(f"\nGRAFANA_PASSWORD={secrets.token_urlsafe(20)}\n")
    load_dotenv(ENV)
    load_dotenv(".env")
    if not (RUNTIME / "access.txt").exists():
        (RUNTIME / "access.txt").write_text(
            f"http://127.0.0.1:8510\n{os.environ['ADMIN_EMAIL']}\n{os.environ['ADMIN_PASSWORD']}\n"
        )
    if "3015" not in (RUNTIME / "access.txt").read_text():
        with (RUNTIME / "access.txt").open("a") as file:
            file.write(f"\nhttp://127.0.0.1:3015/d/estate\nadmin\n{os.environ['GRAFANA_PASSWORD']}\n")
    os.environ.update(
        DATABASE_URL=f"postgresql://estate:{os.environ['POSTGRES_PASSWORD']}@127.0.0.1:55435/estate",
        AUTH_DEV_MODE="false", ADMIN_APPROVAL="true", API_URL="http://127.0.0.1:18090",
        MLFLOW_TRACKING_URI="http://127.0.0.1:5005", MODEL_PATH="runtime/release.joblib",
        OMP_NUM_THREADS="3",
    )


def available(url):
    try:
        with urlopen(url, timeout=5) as response:
            return response.status == 200
    except OSError:
        return False


def serve(name, url, args):
    if available(url):
        return
    log = RUNTIME / f"release-{name}.log"
    with log.open("ab") as stream:
        process = subprocess.Popen([PYTHON, "-m", *args], stdout=stream, stderr=stream,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
    for _ in range(60):
        if available(url):
            return
        if process.poll() is not None:
            break
        time.sleep(1)
    raise RuntimeError(f"Startup failed. See {log}")


def ensure_docker():
    def running():
        try:
            return subprocess.run(["docker", "info"], capture_output=True, timeout=5).returncode == 0
        except subprocess.TimeoutExpired:
            return False

    if running():
        return
    print("Démarrage de Docker Desktop…")
    subprocess.Popen([str(Path(os.environ["ProgramFiles"]) / "Docker/Docker/Docker Desktop.exe")],
                     creationflags=subprocess.CREATE_NO_WINDOW)
    for _ in range(60):
        time.sleep(2)
        if running():
            return
    raise RuntimeError("Docker Desktop indisponible. Vérifiez le moteur Linux.")


def check_services():
    query = "http://127.0.0.1:9095/api/v1/query?query=up%7Bjob%3D%22estate%22%7D"
    for _ in range(30):
        try:
            with urlopen(query, timeout=3) as response:
                targets = json.load(response)["data"]["result"]
            if any(t["value"][1] == "1" for t in targets) and available("http://127.0.0.1:3015/api/health"):
                return
        except OSError:
            pass
        time.sleep(2)
    raise RuntimeError("Vérifiez Prometheus et Grafana avec docker compose -f compose.db.yaml ps")


def main():
    configure()
    ensure_docker()
    print("PostgreSQL, Prometheus et Grafana…")
    subprocess.run(["docker", "compose", "--env-file", str(ENV), "-f", "compose.db.yaml",
                    "up", "-d", "--wait"], check=True)
    subprocess.run([PYTHON, "-m", "alembic", "upgrade", "head"], check=True)
    print("MLflow et modèle…")
    serve("mlflow", "http://127.0.0.1:5005/health", [
        "mlflow", "server", "--host", "127.0.0.1", "--port", "5005", "--workers", "1",
        "--backend-store-uri", "sqlite:///runtime/mlflow.db", "--artifacts-destination", "./runtime/mlartifacts",
    ])
    if not Path(os.environ["MODEL_PATH"]).exists():
        if not (RUNTIME / "candidate.joblib").exists():
            print("Premier entraînement en cours…")
            subprocess.run([PYTHON, "scripts/download_data.py"], check=True)
            subprocess.run([PYTHON, "-X", "utf8", "-m", "estate.train"], check=True)
        subprocess.run([PYTHON, "-m", "scripts.promote"], check=True)
    print("API et interface…")
    serve("api", "http://127.0.0.1:18090/ready", ["uvicorn", "estate.api:app", "--port", "18090"])
    serve("ui", "http://127.0.0.1:8510/_stcore/health", [
        "streamlit", "run", "frontend/app.py", "--server.address", "127.0.0.1",
        "--server.port", "8510", "--server.headless", "true",
    ])
    print("Vérification des métriques…")
    check_services()
    print("Application prête : http://127.0.0.1:8510")
    webbrowser.open("http://127.0.0.1:8510")


if __name__ == "__main__":
    main()
