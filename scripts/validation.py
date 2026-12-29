"""Start the local Windows validation environment with isolated demo data."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import webbrowser
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
runtime = Path("runtime")
runtime.mkdir(exist_ok=True)
accounts = runtime / "demo-accounts.json"
if not accounts.exists():
    accounts.write_text(json.dumps({
        f"{role}@example.com": secrets.token_hex(5) + "Az!"
        for role in ("admin", "client")
    }, indent=2))

os.environ.update(APP_DB="runtime/validation.db", AUTH_DEV_MODE="true",
                  AUTH_SECRET=secrets.token_hex(32), API_URL="http://127.0.0.1:18085")
if not Path(os.environ["APP_DB"]).exists():
    for email, password in json.loads(accounts.read_text()).items():
        command = [sys.executable, "scripts/create_user.py", "--email", email,
                   "--password", password, "--name", email.split("@")[0].title()]
        if email.startswith("admin@"):
            command.append("--admin")
        subprocess.run(command, check=True)


def ready(url):
    try:
        with urlopen(url, timeout=3) as response:
            return response.status == 200
    except OSError:
        return False


def launch(name, url, arguments):
    if ready(url):
        return
    log = runtime / f"validation-{name}.log"
    with log.open("ab") as output:
        process = subprocess.Popen([sys.executable, "-m", *arguments], stdout=output,
                                   stderr=output, creationflags=subprocess.CREATE_NO_WINDOW)
    for _ in range(60):
        if ready(url):
            return
        if process.poll() is not None:
            break
        time.sleep(0.5)
    raise RuntimeError(f"Check {log}")


launch("api", os.environ["API_URL"] + "/health", ["uvicorn", "estate.api:app", "--port", "18085"])
launch("ui", "http://127.0.0.1:8505/_stcore/health", [
    "streamlit", "run", "frontend/app.py", "--server.address", "127.0.0.1",
    "--server.port", "8505", "--server.headless", "true",
])
webbrowser.open("http://127.0.0.1:8505")
