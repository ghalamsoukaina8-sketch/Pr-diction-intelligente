"""Start the Windows application, PostgreSQL and the persistent MLflow server."""
import os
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


def main():
    configure()
    subprocess.run(["docker", "compose", "--env-file", str(ENV), "-f", "compose.db.yaml",
                    "up", "-d", "--wait"], check=True)
    subprocess.run([PYTHON, "-m", "alembic", "upgrade", "head"], check=True)
    serve("mlflow", "http://127.0.0.1:5005/health", [
        "mlflow", "server", "--host", "127.0.0.1", "--port", "5005", "--workers", "1",
        "--backend-store-uri", "sqlite:///runtime/mlflow.db", "--artifacts-destination", "./runtime/mlartifacts",
    ])
    if not Path(os.environ["MODEL_PATH"]).exists():
        print("Database and MLflow ready. Train and promote a model, then run Release.cmd.")
        return
    serve("api", "http://127.0.0.1:18090/ready", ["uvicorn", "estate.api:app", "--port", "18090"])
    serve("ui", "http://127.0.0.1:8510/_stcore/health", [
        "streamlit", "run", "frontend/app.py", "--server.address", "127.0.0.1",
        "--server.port", "8510", "--server.headless", "true",
    ])
    webbrowser.open("http://127.0.0.1:8510")


if __name__ == "__main__":
    main()
