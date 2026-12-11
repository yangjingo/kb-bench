"""Supervise independent children in one trusted KB-Bench container."""
import argparse
import base64
import grp
import json
import os
import secrets
import signal
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

STATE = Path("/run/kb-bench")
STATUS = STATE / "status.json"
INTERNAL = "http://127.0.0.1:8502"
PROXY = "http://127.0.0.1:8501"
HTTP = build_opener(ProxyHandler({}))
STOP = False
DB_ROLES = ("KB_EXECUTE_DATABASE_URL", "KB_SCORE_DATABASE_URL", "KB_EXPORT_DATABASE_URL")
CREDENTIALS = ("KB_DATABASE_URL", *DB_ROLES, "KB_API_TOKEN", "KB_EVAL_TOKENS",
               "VERIFY_LM_API_KEY", "SYNTH_LM_API_KEY", "ANTHROPIC_AUTH_TOKEN",
               "ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY")


def data_dir():
    return Path(os.environ.get("KB_DB", "/app/data/kb.db")).parent


def atomic_write(path, text, mode=0o600):
    temp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(text)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def prepare_mlflow_auth():
    """Persistent operator-only password; do not log it or pass it in argv."""
    STATE.mkdir(mode=0o755, parents=True, exist_ok=True)
    password_path = data_dir() / ".mlflow-admin-password"
    password = os.environ.pop("KB_MLFLOW_ADMIN_PASSWORD", "")
    if not password and password_path.exists():
        password = password_path.read_text(encoding="utf-8").rstrip("\n")
    if not password:
        password = secrets.token_urlsafe(32)
    if len(password) < 16 or len(password) > 128 or any(ch in password for ch in "\r\n\0"):
        raise ValueError("MLflow operator password must be 16–128 characters without line breaks")
    atomic_write(password_path, password + "\n")
    hashed = subprocess.run(["openssl", "passwd", "-6", "-stdin"], input=password + "\n",
                            text=True, capture_output=True, check=True).stdout.strip()
    htpasswd = STATE / "mlflow.htpasswd"
    atomic_write(htpasswd, "kb-admin:" + hashed + "\n", 0o640)
    os.chown(htpasswd, 0, grp.getgrnam("www-data").gr_gid)


def without(*keys):
    return {key: value for key, value in os.environ.items() if key not in keys}


def services():
    mlflow = ["python", "-m", "mlflow", "server", "--host", "127.0.0.1", "--port", "8502",
              "--workers", "1", "--backend-store-uri",
              os.environ.get("KB_MLFLOW_BACKEND_STORE_URI", f"sqlite:///{data_dir()}/mlflow-evaluation.db"),
              "--artifacts-destination", f"file://{data_dir()}/mlflow-artifacts"]
    return {
        "api": (["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000",
                 "--workers", "1"], without(*DB_ROLES)),
        **{role: (["bash", "/app/start.sh", "worker", role], dict(os.environ))
           for role in ("execute", "score", "export")},
        "mlflow": (mlflow, without(*CREDENTIALS)),
        "mlflow_proxy": (["nginx", "-c", "/app/mlflow-nginx.conf", "-g", "daemon off;"],
                         without(*CREDENTIALS)),
    }


def request_stop(_signum, _frame):
    global STOP
    STOP = True


def kill_group(proc, signum):
    try:
        os.killpg(proc.pid, signum)
    except ProcessLookupError:
        pass


def backoff(failures):
    return min(30, 2 ** min(max(failures - 1, 0), 5))


def supervise():
    prepare_mlflow_auth()
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    children = {}
    config = services()
    restarts = dict.fromkeys(config, 0)
    streak = dict.fromkeys(config, 0)
    started = dict.fromkeys(config, 0.0)
    retry = dict.fromkeys(config, 0.0)
    failures = {}
    try:
        while not STOP:
            now = time.monotonic()
            for name, (argv, env) in config.items():
                child = children.get(name)
                if child is not None and child.poll() is not None:
                    kill_group(child, signal.SIGKILL)
                    children.pop(name)
                    restarts[name] += 1
                    streak[name] = 1 if now - started[name] >= 60 else streak[name] + 1
                    retry[name] = now + backoff(streak[name])
                    failures[name] = child.returncode
                    print(f"{name} exited ({child.returncode}); restarting independently", flush=True)
                if name not in children and now >= retry[name] and not STOP:
                    try:
                        children[name] = subprocess.Popen(argv, env=env, start_new_session=True)
                        started[name] = now
                    except OSError as error:
                        restarts[name] += 1
                        streak[name] += 1
                        retry[name] = now + backoff(streak[name])
                        failures[name] = type(error).__name__
            atomic_write(STATUS, json.dumps({
                name: {"pid": children[name].pid if name in children else None,
                       "running": name in children, "restarts": restarts[name],
                       "last_failure": failures.get(name)} for name in config
            }))
            time.sleep(0.5)
    finally:
        for child in children.values():
            kill_group(child, signal.SIGTERM)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and any(child.poll() is None for child in children.values()):
            time.sleep(0.1)
        for child in children.values():
            kill_group(child, signal.SIGKILL)
        for child in children.values():
            child.wait()
        STATUS.unlink(missing_ok=True)


def health():
    status = json.loads(STATUS.read_text(encoding="utf-8"))
    for name in ("api", "execute", "score", "export", "mlflow", "mlflow_proxy"):
        pid = status[name]["pid"]
        if not status[name]["running"] or not pid:
            raise RuntimeError(f"{name} is recovering")
        os.kill(pid, 0)
    with HTTP.open("http://127.0.0.1:8000/healthz", timeout=2):
        pass
    with HTTP.open(INTERNAL + "/health", timeout=2):
        pass
    try:
        HTTP.open(PROXY + "/health", timeout=2).close()
    except HTTPError as error:
        if error.code != 401:
            raise
    else:
        raise RuntimeError("MLflow operator authentication is not enforced")
    password = (data_dir() / ".mlflow-admin-password").read_text(encoding="utf-8").rstrip("\n")
    auth = base64.b64encode(("kb-admin:" + password).encode()).decode()
    with HTTP.open(Request(PROXY + "/health", headers={"Authorization": "Basic " + auth}), timeout=2):
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    if args.status:
        print(STATUS.read_text(encoding="utf-8"))
    elif args.check:
        try:
            health()
        except Exception as error:
            raise SystemExit(f"KB-Bench degraded: {type(error).__name__}") from None
    else:
        supervise()
