"""第二阶段任务 03：MLflow 首次建 Run 不占用 SQLite 写锁的并发行为。"""

import threading
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import mlflow_score_runs
from app.db import Base
from app.mlflow_score_runs import _identity, submission_run
from app.models import MlflowRunClaim

DIGEST = "d" * 64
SNAPSHOT = {
    "dataset": "demo950@demo950", "profile": "full", "judge": {},
    "verifier_digest": DIGEST, "scoring_rules_digest": DIGEST,
    "agent_config": {"harness": {"name": "Pi", "revision": "1.0"},
                     "model": {"name": "Fixture", "snapshot": "fixture-1"}},
}
SCORE = SimpleNamespace(id="asmt_1", verifier_digest=DIGEST, rules_digest=DIGEST)


class FakeRun:
    def __init__(self, run_id, tags):
        self.info = SimpleNamespace(run_id=run_id, status="RUNNING", run_name="")
        self.data = SimpleNamespace(tags=dict(tags), params={})


class FakeExperiment:
    def __init__(self, experiment_id):
        self.experiment_id = experiment_id
        self.lifecycle_stage = "active"
        self.tags = {}


class CrashAfterCreate(Exception):
    pass


class FakeClient:
    """MLflow 假客户端：可控挂起、延迟与建 Run 后崩溃。"""

    def __init__(self, *, delay=0.0, gate=None, crash_after_create=False):
        self.delay = delay
        self.gate = gate
        self.crash_after_create = crash_after_create
        self.lock = threading.Lock()
        self.experiments = {}
        self.runs = {}
        self.created = []
        self.create_calls = 0
        self.entered_create = threading.Event()

    def get_experiment_by_name(self, name):
        return self.experiments.get(name)

    def create_experiment(self, name, tags=None):
        experiment = FakeExperiment(f"exp-{len(self.experiments) + 1}")
        self.experiments[name] = experiment
        return experiment

    def set_experiment_tag(self, experiment_id, key, value):
        for experiment in self.experiments.values():
            if experiment.experiment_id == experiment_id:
                experiment.tags[key] = value

    def search_runs(self, experiment_ids, filter_string="", max_results=2):
        key = filter_string.split("= '")[1].rstrip("'")
        run = self.runs.get(key)
        return [run] if run else []

    def create_run(self, experiment, run_name="", tags=None):
        with self.lock:
            self.create_calls += 1
        self.entered_create.set()
        if self.gate is not None:
            assert self.gate.wait(timeout=30), "test gate never opened"
        if self.delay:
            time.sleep(self.delay)
        with self.lock:
            run = FakeRun(f"run-{len(self.runs) + 1}", tags or {})
            self.runs[tags["kb_score_key"]] = run
            self.created.append(run)
        if self.crash_after_create:
            raise CrashAfterCreate
        return run

    def get_run(self, run_id):
        for run in self.runs.values():
            if run.info.run_id == run_id:
                return run
        if run_id.startswith("run-"):
            return FakeRun(run_id, {})  # 模拟真实 MLflow：按 id 取回远端已有 Run
        raise ValueError(run_id)


@pytest.fixture
def business_db(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'business.db').as_posix()}")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


def _consume(sessions, client, tenant="tenant-a", submission_id="sub_1", **kwargs):
    with sessions() as db:
        return submission_run(db, client, tenant, submission_id, SNAPSHOT,
                              score=SimpleNamespace(id="asmt_1", verifier_digest=DIGEST,
                                                    rules_digest=DIGEST), **kwargs)


def _claim_row(engine, key):
    with engine.connect() as connection:
        row = connection.exec_driver_sql(
            "SELECT owner, run_id FROM mlflow_run_claims WHERE key = ?", (key,)).fetchone()
    return None if row is None else tuple(row)


def test_suspended_mlflow_keeps_business_writes_flow(business_db):
    """建 Run 被人为挂起时，另一 SQLite 连接仍能完成提交与审核写入。"""
    engine, sessions = business_db
    gate = threading.Event()
    client = FakeClient(gate=gate)
    outcome = {}

    def owner():
        try:
            outcome["run"] = _consume(sessions, client)
        except BaseException as error:  # pragma: no cover - surfaced via assertion below
            outcome["error"] = error

    worker = threading.Thread(target=owner)
    worker.start()
    assert client.entered_create.wait(timeout=10), "owner never reached create_run"

    started = time.monotonic()
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO submission_token_usage (token_digest, used) VALUES ('submit-key', 1)")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE submission_token_usage SET used = 2 WHERE token_digest = 'submit-key'")
    elapsed = time.monotonic() - started
    assert elapsed < 5, f"business writes blocked for {elapsed:.1f}s while MLflow was suspended"

    gate.set()
    worker.join(timeout=30)
    assert "error" not in outcome
    assert client.created and len(client.created) == 1


def test_double_consumers_share_one_run_per_key(business_db):
    """双消费者并发同一提交：一个逻辑键只建一个 Run；不同租户互不复用。"""
    engine, sessions = business_db
    client = FakeClient(delay=0.3)
    results = {}

    def consume(label, tenant, submission_id):
        results[label] = _consume(sessions, client, tenant=tenant, submission_id=submission_id)

    workers = [threading.Thread(target=consume, args=("a1", "tenant-a", "sub_1")),
               threading.Thread(target=consume, args=("a2", "tenant-a", "sub_1"))]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=30)
    assert len(client.created) == 1, "same logical key must create exactly one run"
    assert results["a1"].info.run_id == results["a2"].info.run_id

    consume("b1", "tenant-b", "sub_1")
    assert len(client.created) == 2, "another tenant must get its own run"
    assert results["b1"].info.run_id != results["a1"].info.run_id


def test_crash_before_writeback_recovers_by_key(business_db):
    """远端建 Run 成功后本地回写前崩溃：重启按原键查回，不重复写入。"""
    engine, sessions = business_db
    client = FakeClient(crash_after_create=True)
    with pytest.raises(CrashAfterCreate):
        _consume(sessions, client)
    assert len(client.created) == 1

    recovered = _consume(sessions, client)
    assert recovered.info.run_id == client.created[0].info.run_id
    assert len(client.created) == 1, "restart must reuse the existing run"


def test_recorded_claim_short_circuits_remote_lookup(business_db):
    """已记录 run_id 的选举行允许直接取回 Run，避免远端查询竞态。"""
    engine, sessions = business_db
    key = _identity("tenant-a", "sub_1", SNAPSHOT,
                    SimpleNamespace(id="asmt_1", verifier_digest=DIGEST, rules_digest=DIGEST))[1]
    with sessions.begin() as db:
        db.add(MlflowRunClaim(key=key, claimed_at=time.time(), run_id="run-already-made"))
    client = FakeClient()  # 远端 search_runs 查不到任何 Run
    run = _consume(sessions, client)
    assert run.info.run_id == "run-already-made"
    assert client.created == []


def test_active_creator_renews_claim_across_ttl(business_db, monkeypatch):
    """活跃创建者续租跨过 TTL：等候者不接管，同一逻辑键只建一个 Run。"""
    engine, sessions = business_db
    monkeypatch.setattr(mlflow_score_runs, "CLAIM_TTL_S", 0.3)
    key = _identity("tenant-a", "sub_1", SNAPSHOT,
                    SimpleNamespace(id="asmt_1", verifier_digest=DIGEST, rules_digest=DIGEST))[1]
    gate = threading.Event()
    client = FakeClient(gate=gate)
    results, errors = {}, {}

    def consume(label):
        try:
            results[label] = _consume(sessions, client)
        except BaseException as error:  # pragma: no cover - surfaced via assertion below
            errors[label] = error

    owner = threading.Thread(target=consume, args=("a",))
    owner.start()
    assert client.entered_create.wait(timeout=10), "owner never reached create_run"

    time.sleep(1.0)  # 远超缩短后的 TTL；没有续租时 claim 此时已经过期。
    started = time.monotonic()
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO submission_token_usage (token_digest, used) VALUES ('submit-key', 1)")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE submission_token_usage SET used = 2 WHERE token_digest = 'submit-key'")
    elapsed = time.monotonic() - started
    assert elapsed < 5, f"business writes blocked for {elapsed:.1f}s while the claim was renewed"

    active_claim = _claim_row(engine, key)
    assert active_claim is not None and active_claim[0] and active_claim[1] is None
    waiter = threading.Thread(target=consume, args=("b",))
    waiter.start()
    time.sleep(0.6)  # 旧实现中 B 会在此窗口内接管并进入 create_run。
    assert _claim_row(engine, key) == active_claim, "a waiter must not take over an active claim"
    assert client.create_calls == 1, "only the active owner may call create_run"
    assert len(client.created) == 0, "create_run is still suspended on the gate"

    gate.set()
    owner.join(timeout=30)
    waiter.join(timeout=30)
    assert not owner.is_alive() and not waiter.is_alive()
    assert not errors, f"unexpected errors: {errors!r}"
    assert set(results) == {"a", "b"}
    assert len(client.created) == 1, "same logical key must create exactly one run"
    assert results["a"].info.run_id == results["b"].info.run_id == client.created[0].info.run_id


def test_stale_owner_cannot_overwrite_or_release_new_claim(business_db):
    """claim 过期被接管后，旧 owner 的迟到回写与释放都不能影响新 owner。"""
    engine, _ = business_db
    key = "claim-key"
    assert mlflow_score_runs._claim_creation(engine, key, "owner-a") == ("owner", None)
    # 模拟 A 的租约过期，无需真实等待 TTL。
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE mlflow_run_claims SET claimed_at = ? WHERE key = ?",
            (time.time() - mlflow_score_runs.CLAIM_TTL_S - 1, key))
    assert mlflow_score_runs._claim_creation(engine, key, "owner-b") == ("owner", None)

    assert mlflow_score_runs._record_claim(engine, key, "owner-a", "run-a") is False
    assert _claim_row(engine, key) == ("owner-b", None), "A must not overwrite B's claim"
    assert mlflow_score_runs._release_claim(engine, key, "owner-a") is False
    assert _claim_row(engine, key) == ("owner-b", None), "A must not release B's claim"

    assert mlflow_score_runs._record_claim(engine, key, "owner-b", "run-b") is True
    assert _claim_row(engine, key) == ("owner-b", "run-b")

    # B 已记录结果后，A 的迟到操作仍不能删除或覆盖。
    assert mlflow_score_runs._release_claim(engine, key, "owner-a") is False
    assert mlflow_score_runs._record_claim(engine, key, "owner-a", "run-a") is False
    assert _claim_row(engine, key) == ("owner-b", "run-b")
