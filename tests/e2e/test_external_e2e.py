"""第二阶段任务 01：两类外部提交在干净环境下的端到端回归。

构建 wheel 并安装到全新虚拟环境，连接真实 FastAPI、隔离 SQLite 与 Score Worker，
全程不导入仓库内 CLI 源码，也不启动正式执行器。普通答卷与 Terminal-v2 产物
分别覆盖预览、冻结、校验、上传、查分、重评、审核、查榜。
"""

from __future__ import annotations

import hashlib
import http.cookiejar
import io
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "website/backend"
DEMO_SEED = BACKEND / "seed_data/evalset_demo950.jsonl"
DEMO_DATASET = "demo950@demo950"
TERMINAL_DATASET = "terminal-v2@pilot-1"
JUDGE_VERSION = "dspy-judge/1"
ARTIFACT_VERIFIER_VERSION = "artifact-json/1"
PARTICIPANT_TOKEN = "e2e-participant-token-0001"
REVIEWER_TOKEN = "e2e-reviewer-token-00000002"
ADMIN_USER = "e2e-admin"
ADMIN_PASSWORD = "e2e-admin-password"
PARTICIPANT_SCOPES = ["dataset:read", "eval:read", "eval:run", "submission:write", "trace:read"]
REVIEWER_SCOPES = ["dataset:read", "eval:read", "submission:review"]
EXECUTION_KINDS = ("execute", "execute_bound", "execute_retrieval", "execute_certified", "certified_retrieval")
ARTIFACT_PATH = "output/reconciliation.json"
AGENT_CONFIG = """schema_version: agent_config/v2
model:
  name: e2e-model
  provider: internal
  snapshot: snapshot-e2e
harness:
  name: e2e-harness
  revision: 1.0.0
  adapter: external
"""


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _spawn(command, cwd, env, log_path):
    log = log_path.open("wb")
    return subprocess.Popen([*command], cwd=str(cwd), env=env, stdout=log, stderr=log)


def _terminate(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


# ---------------------------------------------------------------------------
# 模拟裁判网关：OpenAI 兼容 chat completions，按参考答案确定性判分。
# ---------------------------------------------------------------------------


class _MockJudge(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _reply(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._reply(200, {"data": [{"id": "mock-judge"}]})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        verdict, reason = _mock_verdict(json.loads(raw))
        content = json.dumps({"verdict": verdict, "reason": reason}, ensure_ascii=False)
        self._reply(200, {
            "id": "mock-judge", "object": "chat.completion", "model": "mock-judge",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        })


def _mock_verdict(request):
    user = [message for message in request.get("messages", []) if message.get("role") == "user"]
    fields = _parse_fields(user[-1]["content"] if user else "")
    try:
        task = json.loads(fields["task"])
        candidate = json.loads(fields["candidate"])
        reference = json.loads(fields["reference"])
    except (KeyError, ValueError):
        return "incorrect", "unparseable judge payload"
    if isinstance(candidate, dict):
        candidate = candidate.get("answer")
    accepted = set(_answer_variants(reference))
    if isinstance(task, dict):
        for option in task.get("options") or []:
            label = str(option.get("label", "")).strip().casefold()
            if label in accepted:
                accepted.add(str(option.get("text", "")).strip().casefold())
    verdict = "correct" if str(candidate).strip().casefold() in accepted else "incorrect"
    return verdict, "mock gateway deterministic verdict"


def _answer_variants(reference):
    if isinstance(reference, dict):
        reference = reference.get("answer")
    values = reference if isinstance(reference, (list, tuple)) else [reference]
    return [str(value).strip().casefold() for value in values if value is not None]


def _parse_fields(text):
    fields = {}
    markers = list(re.finditer(r"\[\[ ## (\w+) ## \]\]", text))
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        fields[marker.group(1)] = text[marker.end():end].strip()
    return fields


@pytest.fixture(scope="session")
def mock_judge():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockJudge)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


# ---------------------------------------------------------------------------
# 服务端：隔离 FastAPI + Score Worker + 种子数据。
# ---------------------------------------------------------------------------


def _service_env(root: Path, judge_url: str) -> dict:
    env = {key: value for key, value in os.environ.items()
           if key.lower() not in {"http_proxy", "https_proxy", "all_proxy"}}
    env["PYTHONPATH"] = str(REPO)  # backend imports src.* from the repo root
    env.update({
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        "PYTHONNOUSERSITE": "1",
        "KB_DB": str(root / "e2e-kb.db"),
        "KB_ARTIFACT_ROOT": str(root / "objects"),
        "VERIFY_LM_BASE_URL": judge_url,
        "VERIFY_LM_API_KEY": "e2e-judge-secret",
        "VERIFY_LM_MODEL": "mock-judge",
        "KB_EVAL_TOKENS": json.dumps({
            PARTICIPANT_TOKEN: {"tenant": "tenant-a", "actor": "participant-e2e",
                                "scopes": PARTICIPANT_SCOPES},
            REVIEWER_TOKEN: {"tenant": "tenant-a", "actor": "reviewer-e2e",
                             "scopes": REVIEWER_SCOPES},
        }),
        "KB_ADMIN_USERNAME": ADMIN_USER,
        "KB_ADMIN_PASSWORD": ADMIN_PASSWORD,
        "KB_ADMIN_TENANT": "local",
        "KB_E2E_SEED_ROOT": str(root / "seed"),
    })
    return env


def _write_terminal_seed(root: Path):
    """构造单题 Terminal-v2 产物题包，公开面不含私有答案。"""
    task = "stock-ledger-replay"
    schema = {"type": "object", "properties": {"balances": {"type": "array", "items": {"type": "integer"}}},
              "required": ["balances"], "additionalProperties": False}
    expected = {"balances": [5, 3]}
    expected_file = f"private/tasks/{task}/expected.json"
    files = {
        "public/instruction.md": b"# Terminal pilot\n",
        "public/examples/reconciliation.json": b'{"balances":[0]}',
        "public/evalset.jsonl": json.dumps({
            "id": task, "question": "Reconcile inventory.", "difficulty": "L2",
            "question_type": "data_processing", "format": "structured", "output_schema": schema,
        }).encode(),
        f"public/tasks/{task}/schema.json": json.dumps(schema).encode(),
        f"public/tasks/{task}/submission.json": json.dumps({"task_id": task, "kind": "artifact", "output": {
            "path": ARTIFACT_PATH, "media_type": "application/json", "max_bytes": 65536,
            "schema": "schema.json",
        }}).encode(),
        "private/grading.jsonl": json.dumps({"id": task, "artifact": ARTIFACT_PATH, "expected": expected_file}).encode(),
        expected_file: json.dumps(expected).encode(),
    }
    package = root / "seed" / "terminal2.0"
    for name, content in files.items():
        path = package / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (package / "manifest.json").write_text(json.dumps({
        "schema_version": "dataset_directory/v1", "track": "terminal-v2", "version": "pilot-1",
        "visibility": "public", "source_revision": "e2e", "submission_kind": "artifact", "task_count": 1,
        "files": [{"path": name, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                  for name, raw in files.items()],
    }), encoding="utf-8")


SEED_SCRIPT = """
import os, sys
from pathlib import Path
from app.auth import set_admin_password
from app.dataset_import import sync_dataset_directory
from app.db import Base, SessionLocal, engine
from app.evaluation_auth import Principal

Base.metadata.create_all(engine)
with SessionLocal() as db:
    set_admin_password(db, os.environ['KB_ADMIN_USERNAME'], os.environ.get('KB_ADMIN_TENANT', 'local'),
                       os.environ['KB_ADMIN_PASSWORD'])
    publisher = Principal('e2e-seed', 'e2e-seed', frozenset({'dataset:publish'}))
    for entry in sync_dataset_directory(db, publisher, Path(os.environ['KB_E2E_SEED_ROOT'])):
        print(entry.status, entry.message, file=sys.stderr)
"""


def _demo_golden():
    """从冻结种子读取 30 题的答案标签，供测试构造正确/错误作答。"""
    golden = {}
    for line in DEMO_SEED.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        task = json.loads(line)
        if task.get("status") == "ACCEPTED":
            golden[task["id"]] = {"labels": task.get("answer_labels") or [],
                                  "options": task.get("options") or []}
    return golden


def _wait_healthz(base, is_down, deadline_s=90):
    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        if is_down():
            raise RuntimeError("service process exited during startup")
        try:
            with urllib.request.urlopen(f"{base}/healthz", timeout=2) as response:
                if json.loads(response.read()).get("ok") is True:
                    return
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(0.5)
    raise RuntimeError("service did not become healthy in time")


@pytest.fixture(scope="session")
def stack(tmp_path_factory, mock_judge):
    root = tmp_path_factory.mktemp("e2e-stack")
    dist = tmp_path_factory.mktemp("e2e-dist")
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(dist)], cwd=str(REPO), check=True,
                   capture_output=True)
    wheel = next(dist.glob("kb_bench-*-py3-none-any.whl"))
    _write_terminal_seed(root)

    env = _service_env(root, mock_judge)
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    uvicorn = _spawn(["uv", "run", "--no-sync", "python", "-m", "uvicorn", "app.main:app",
                      "--host", "127.0.0.1", "--port", str(port)], BACKEND, env, root / "api.log")
    worker = None
    try:
        _wait_healthz(base, lambda: uvicorn.poll() is not None)
        seed = subprocess.run(["uv", "run", "--no-sync", "python", "-c", SEED_SCRIPT],
                              cwd=str(BACKEND), env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
        assert seed.returncode == 0, f"seed failed:\n{seed.stdout}\n{seed.stderr}"
        worker = _spawn(["uv", "run", "--no-sync", "python", "-m", "app.evaluation_worker", "score"],
                        BACKEND, env, root / "worker.log")
        yield {"base": base, "env": env, "db": root / "e2e-kb.db", "wheel": wheel, "work": root}
    finally:
        if worker is not None:
            _terminate(worker)
        _terminate(uvicorn)


# ---------------------------------------------------------------------------
# 客户端：全新 venv 只装 wheel，绝不接触仓库内 CLI 源码。
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def client(stack, tmp_path_factory):
    venv_dir = tmp_path_factory.mktemp("e2e-client-venv")
    venv_python = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(["uv", "venv", "--python", sys.executable, str(venv_dir)], check=True, capture_output=True)
    subprocess.run(["uv", "pip", "install", "--python", str(venv_python), str(stack["wheel"])],
                   check=True, capture_output=True)

    sanity = subprocess.run([str(venv_python), "-c",
                             "import bench_cli; print(list(bench_cli.__path__));"
                             "import harness"], capture_output=True, text=True)
    assert sanity.returncode != 0, "wheel must not ship the harness runner"
    location = sanity.stdout.strip().replace("\\", "/")
    assert "site-packages" in location, location

    workspace = tmp_path_factory.mktemp("e2e-workspace")
    (workspace / "agent.yaml").write_text(AGENT_CONFIG, encoding="utf-8")
    env = {key: value for key, value in os.environ.items()
           if key.lower() not in {"http_proxy", "https_proxy", "all_proxy", "pythonpath",
                                  "kb_api_token", "kb_site_api", "kb_eval_tokens"}}
    env.update({
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        "PYTHONNOUSERSITE": "1",
        "KB_SITE_API": stack["base"],
        "KB_API_TOKEN": PARTICIPANT_TOKEN,
    })

    def run(*args, timeout=300):
        result = subprocess.run([str(venv_python), "-m", "bench_cli.cli", "--json", *args],
                                cwd=str(workspace), env=env, capture_output=True, text=True,
                                encoding="utf-8", timeout=timeout)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        assert lines, f"CLI produced no output:\n{result.stderr}"
        envelope = json.loads(lines[-1])
        if result.returncode == 0 and isinstance(envelope.get("data"), dict):
            envelope = envelope["data"]
        return result.returncode, envelope

    return run, workspace


# ---------------------------------------------------------------------------
# HTTP 助手：测试进程直连服务端做查分、审核、榜单与数据库断言。
# ---------------------------------------------------------------------------


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                       urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def _request(opener, method, url, *, token=None, payload=None, headers=None):
    body = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=body, method=method)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("X-Api-Token", token)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def _json_response(pair):
    status, raw = pair
    return status, json.loads(raw)


def _wait_for(opener, url, token, until, timeout_s=90, description="condition"):
    deadline = time.monotonic() + timeout_s
    last = {}
    while time.monotonic() < deadline:
        last = _json_response(_request(opener, "GET", url, token=token))[1]
        if until(last):
            return last
        time.sleep(1)
    raise AssertionError(f"timed out waiting for {description}: {json.dumps(last, ensure_ascii=False)[:500]}")


def _review(stack, submission_id, assessment_set_id, reason="e2e review"):
    opener = _opener()
    status, raw = _request(opener, "POST", f"{stack['base']}/api/v2/submissions/{submission_id}/review",
                           token=REVIEWER_TOKEN,
                           payload={"decision": "verify", "reason": reason, "review_revision": 0,
                                    "assessment_set_id": assessment_set_id})
    assert status == 200, f"review failed: {raw[:300]}"


def _board_entry(stack, dataset):
    status, boards = _json_response(_request(
        _opener(), "GET", f"{stack['base']}/api/v2/leaderboards?dataset={dataset}"))
    assert status == 200
    assert len(boards["items"]) == 1, f"expected one board, got {boards['items']}"
    board = boards["items"][0]
    status, entries = _json_response(_request(
        _opener(), "GET", f"{stack['base']}/api/v2/leaderboards/{board['board_id']}/entries"))
    assert status == 200
    return entries["items"]


def _db(db_path, sql):
    connection = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


def _assert_no_execution_jobs(db_path):
    placeholders = ",".join("?" for _ in EXECUTION_KINDS)
    connection = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        jobs = connection.execute(
            f"SELECT kind, COUNT(*) FROM evaluation_jobs WHERE kind IN ({placeholders}) GROUP BY kind",
            EXECUTION_KINDS).fetchall()
        runs = connection.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0]
    finally:
        connection.close()
    assert jobs == [], f"formal execution jobs were created: {jobs}"
    assert runs == 0, "managed evaluations must stay empty"


def _rescore_and_verify(stack, submission_id, base_set_id, verifier_version=JUDGE_VERSION):
    opener = _opener()
    status, raw = _request(
        opener, "POST", f"{stack['base']}/api/v2/submissions/{submission_id}/rescore",
        token=REVIEWER_TOKEN, payload={"verifier_version": verifier_version})
    assert status == 202, f"rescore failed: {raw[:300]}"
    current = _wait_for(opener, f"{stack['base']}/api/v2/submissions/{submission_id}", PARTICIPANT_TOKEN,
                        lambda view: view.get("assessment_set_id") not in (None, base_set_id),
                        description="rescored version")
    assert current["reviewed_set_id"] == base_set_id, "reviewed version must stay published"
    status, sets = _json_response(_request(
        opener, "GET", f"{stack['base']}/api/v2/submissions/{submission_id}/assessments",
        token=REVIEWER_TOKEN))
    assert status == 200 and len(sets["items"]) == 2, "rescore must add exactly one new version"


# ---------------------------------------------------------------------------
# 普通答卷全流程。
# ---------------------------------------------------------------------------


def test_normal_answers_end_to_end(stack, client):
    run, workspace = client
    token = PARTICIPANT_TOKEN
    base = stack["base"]

    status, listing = run("list")
    assert status == 0
    datasets = [item.get("dataset_id") or item.get("id") for item in listing.get("items", [])]
    assert DEMO_DATASET in datasets, listing

    status, preview = run("eval", "-c", "agent.yaml", "-d", DEMO_DATASET, "--profile", "full")
    assert status == 0, preview
    assert preview.get("dataset_digest") and "plan_id" not in preview, "dry-run preview must not freeze a plan"

    status, frozen = run("eval", "-c", "agent.yaml", "-d", DEMO_DATASET, "--profile", "full",
                         "--plan-file", "plan-demo.json", "--idempotency-key", "e2e-plan-demo")
    assert status == 0
    plan_file = workspace / "plan-demo.json"
    assert plan_file.is_file()
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    assert plan["plan_id"] == frozen["plan_id"]
    assert len(plan["tasks"]) == 30
    plan_text = json.dumps(plan, ensure_ascii=False)
    assert "answer_labels" not in plan_text and "golden" not in plan_text

    status, refrozen = run("eval", "-c", "agent.yaml", "-d", DEMO_DATASET, "--profile", "full",
                           "--plan-file", "plan-demo-retry.json", "--idempotency-key", "e2e-plan-demo")
    assert status == 0 and refrozen["plan_id"] == frozen["plan_id"], "same key must replay the same plan"

    golden = _demo_golden()
    task_ids = [task["id"] for task in plan["tasks"]]
    rows = []
    for index, task_id in enumerate(task_ids):
        if index == 29:
            continue  # 漏交一题，覆盖缺交分母
        info = golden[task_id]
        if index == 28:
            answer = "e2e 故意错误答案"
        else:
            label = info["labels"][0]
            answer = next((str(option["text"]) for option in info["options"]
                           if str(option.get("label")) == label), label)
        rows.append({"task_id": task_id, "repeat_index": 1, "execution_attempt": 1,
                     "status": "completed", "output": {"answer": answer}})
    results = workspace / "results-demo.jsonl"
    results.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")

    status, _ = run("bundle", results.name, "--plan", "plan-demo.json", "--out-dir", "bundle-demo")
    assert status == 0

    status, validation = run("eval", "--bundle", "bundle-demo")
    assert status == 0 and validation.get("valid") is True, validation

    status, submitted = run("eval", "--bundle", "bundle-demo", "--execute",
                            "--idempotency-key", "e2e-submit-demo", "--timeout", "120")
    assert status == 0, submitted
    submission_id = submitted["submission_id"]
    assert submitted["status"] == "scored"
    summary = submitted["summary"]
    assert summary["passed"] == 28 and summary["total"] == 30
    assert summary["coverage"]["submitted"] == 29 and summary["coverage"]["expected"] == 30
    assert summary["reason_counts"] == {"MATCH": 28, "MISSING": 1, "WRONG_ANSWER": 1}

    opener = _opener()
    view = _json_response(_request(opener, "GET", f"{base}/api/v2/submissions/{submission_id}",
                                   token=token))[1]
    assert view["review_status"] == "pending"
    base_set_id = view["assessment_set_id"]

    retry_code, retry = run("eval", "--bundle", "bundle-demo", "--execute",
                            "--idempotency-key", "e2e-submit-demo", "--timeout", "120")
    assert retry_code == 0 and retry["submission_id"] == submission_id, "same key must replay the submission"
    assert retry["assessment_set_id"] == base_set_id
    usage = _db(stack["db"], "SELECT used FROM submission_token_usage")
    assert [row[0] for row in usage] == [1], f"idempotent retries must not re-charge quota: {usage}"

    changed = dict(rows[0])
    changed["output"] = {"answer": "e2e 篡改后的答案"}
    tampered = workspace / "results-tampered.jsonl"
    tampered.write_text(json.dumps(changed, ensure_ascii=False) + "\n", encoding="utf-8")
    run("bundle", tampered.name, "--plan", "plan-demo.json", "--out-dir", "bundle-tampered")
    conflict_code, conflict = run("eval", "--bundle", "bundle-tampered", "--execute",
                                  "--idempotency-key", "e2e-submit-demo")
    assert conflict_code != 0 and conflict["error"]["code"] == "IDEMPOTENCY_CONFLICT", conflict
    assert _db(stack["db"], "SELECT used FROM submission_token_usage")[0][0] == 1

    status, boards = _json_response(_request(
        opener, "GET", f"{base}/api/v2/leaderboards?dataset={DEMO_DATASET}"))
    assert status == 200 and boards["items"] == [], "unreviewed scores must stay off the board"

    _review(stack, submission_id, base_set_id)
    reviewed = _json_response(_request(opener, "GET",
                                       f"{base}/api/v2/submissions/{submission_id}",
                                       token=token))[1]
    assert reviewed["review_status"] != "pending" and reviewed["reviewed_set_id"] == base_set_id

    entries = _board_entry(stack, DEMO_DATASET)
    assert [entry["submission_id"] for entry in entries] == [submission_id]
    assert entries[0]["assessment_set_id"] == base_set_id

    _rescore_and_verify(stack, submission_id, base_set_id)
    entries = _board_entry(stack, DEMO_DATASET)
    assert entries[0]["assessment_set_id"] == base_set_id, "board must keep the reviewed version"
    _assert_no_execution_jobs(stack["db"])


# ---------------------------------------------------------------------------
# Terminal-v2 产物全流程。
# ---------------------------------------------------------------------------


def _artifact_bundle(run, workspace, plan_file, name, payload):
    artifact = workspace / f"{name}.json"
    artifact.write_bytes(payload)
    status, _ = run("bundle", artifact.name, "--plan", plan_file, "--out-dir", f"bundle-{name}")
    assert status == 0
    return payload


def test_terminal_artifact_end_to_end(stack, client):
    run, workspace = client
    token = PARTICIPANT_TOKEN
    base = stack["base"]

    status, frozen = run("eval", "-c", "agent.yaml", "-d", TERMINAL_DATASET, "--profile", "full",
                         "--plan-file", "plan-t2.json", "--idempotency-key", "e2e-plan-t2")
    assert status == 0, frozen
    plan = json.loads((workspace / "plan-t2.json").read_text(encoding="utf-8"))
    assert plan["tasks"][0]["id"] == "stock-ledger-replay"

    correct = json.dumps({"balances": [5, 3]}).encode()
    wrong = json.dumps({"balances": [3, 5]}).encode()

    _artifact_bundle(run, workspace, "plan-t2.json", "wrong", wrong)
    status, validation = run("eval", "--bundle", "bundle-wrong")
    assert status == 0 and validation.get("valid") is True
    status, wrong_result = run("eval", "--bundle", "bundle-wrong", "--execute",
                               "--idempotency-key", "e2e-submit-t2-wrong", "--timeout", "120")
    assert status == 0, wrong_result
    assert wrong_result["status"] == "scored"
    assert wrong_result["summary"]["passed"] == 0
    assert wrong_result["summary"]["reason_counts"] == {"ARTIFACT_MISMATCH": 1}

    _artifact_bundle(run, workspace, "plan-t2.json", "correct", correct)
    status, submitted = run("eval", "--bundle", "bundle-correct", "--execute",
                            "--idempotency-key", "e2e-submit-t2", "--timeout", "120")
    assert status == 0, submitted
    submission_id = submitted["submission_id"]
    summary = submitted["summary"]
    assert summary["passed"] == 1 and summary["total"] == 1
    assert summary["coverage"]["submitted"] == 1

    opener = _opener()
    status, archive = _request(opener, "GET", f"{base}/api/v2/submissions/{submission_id}/artifact", token=token)
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        assert bundle.read(ARTIFACT_PATH) == correct

    view = _json_response(_request(opener, "GET", f"{base}/api/v2/submissions/{submission_id}",
                                   token=token))[1]
    base_set_id = view["assessment_set_id"]
    status, boards = _json_response(_request(
        opener, "GET", f"{base}/api/v2/leaderboards?dataset={TERMINAL_DATASET}"))
    assert status == 200 and boards["items"] == []

    _review(stack, submission_id, base_set_id)
    entries = _board_entry(stack, TERMINAL_DATASET)
    assert [entry["submission_id"] for entry in entries] == [submission_id]
    assert entries[0]["assessment_set_id"] == base_set_id
    assert entries[0]["summary"]["overall"] == 100

    _rescore_and_verify(stack, submission_id, base_set_id, ARTIFACT_VERIFIER_VERSION)
    entries = _board_entry(stack, TERMINAL_DATASET)
    assert entries[0]["assessment_set_id"] == base_set_id, "board must keep the reviewed version"
    _assert_no_execution_jobs(stack["db"])
