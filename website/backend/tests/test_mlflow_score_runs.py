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

    def __init__(self, *, delay=0.0, gate=None, crash_after_create=False,
                 raise_after_create=None):
        self.delay = delay
        self.gate = gate
        self.crash_after_create = crash_after_create
        self.raise_after_create = raise_after_create
        self.lock = threading.Lock()
        self.experiments = {}
        self.runs = {}  # key -> 按创建顺序排列的 Run；重复创建会保留而不是互相覆盖
        self.created = []
        self.create_calls = 0
        self.entered_create = threading.Event()
        self.hidden_lookups = 0  # 接下来多少次 search_runs 暂时看不到已存在的 Run
        self.search_hook = None  # 可选的 lookup 钩子；取完快照后调用，便于制造陈旧结果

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
        with self.lock:
            if self.hidden_lookups:
                self.hidden_lookups -= 1
                matches = []
            else:
                matches = list(self.runs.get(key, []))
        if self.search_hook is not None:
            self.search_hook(key)
        return matches[:max_results]

    def create_run(self, experiment, run_name="", tags=None):
        with self.lock:
            self.create_calls += 1
        self.entered_create.set()
        if self.gate is not None:
            assert self.gate.wait(timeout=30), "test gate never opened"
        if self.delay:
            time.sleep(self.delay)
        with self.lock:
            run = FakeRun(f"run-{len(self.created) + 1}", tags or {})
            self.runs.setdefault(tags["kb_score_key"], []).append(run)
            self.created.append(run)
        if self.crash_after_create:
            raise CrashAfterCreate
        if self.raise_after_create is not None:
            raise self.raise_after_create
        return run

    def get_run(self, run_id):
        with self.lock:
            for runs in self.runs.values():
                for run in runs:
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
            "SELECT owner, run_id, pending_since FROM mlflow_run_claims WHERE key = ?",
            (key,)).fetchone()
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
    assert active_claim[2] is not None, "creation intent must be durable before create_run"
    with engine.connect() as connection:
        renewed_at = connection.exec_driver_sql(
            "SELECT claimed_at FROM mlflow_run_claims WHERE key = ?", (key,)).scalar_one()
    assert renewed_at > active_claim[2], "heartbeat must renew while create_run is blocked"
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
    assert _claim_row(engine, key) == ("owner-b", None, None), "A must not overwrite B's claim"
    assert mlflow_score_runs._release_claim(engine, key, "owner-a") is False
    assert _claim_row(engine, key) == ("owner-b", None, None), "A must not release B's claim"

    assert mlflow_score_runs._record_claim(engine, key, "owner-b", "run-b") is True
    assert _claim_row(engine, key) == ("owner-b", "run-b", None)

    # 等待者可能先于创建者完成对账。相同 ID 可重复确认，不允许换成其他 ID。
    assert mlflow_score_runs._record_claim(engine, key, "owner-b", "run-b") is True
    assert mlflow_score_runs._record_claim(engine, key, "owner-b", "run-other") is False
    # B 已记录结果后，A 的迟到操作仍不能删除或覆盖。
    assert mlflow_score_runs._release_claim(engine, key, "owner-a") is False
    assert mlflow_score_runs._record_claim(engine, key, "owner-a", "run-a") is False
    assert _claim_row(engine, key) == ("owner-b", "run-b", None)


def test_stale_empty_lookup_cannot_create_after_ownership_loss(business_db):
    """旧 owner 的第二次 lookup 返回陈旧空结果时已失租：create 前校验阻止重复 Run。"""
    engine, sessions = business_db
    key = _identity("tenant-a", "sub_1", SNAPSHOT, SCORE)[1]
    client = FakeClient()
    at_stale_lookup = threading.Event()
    release_stale_lookup = threading.Event()
    owner_thread = {}
    owner_lookups = [0]

    def block_owner_lookup(lookup_key):
        # 第一次 lookup 在选举前；第二次在成为 owner 后、create 前。
        if threading.current_thread() is not owner_thread["thread"]:
            return
        owner_lookups[0] += 1
        if owner_lookups[0] == 2:
            at_stale_lookup.set()
            assert release_stale_lookup.wait(timeout=30), "test never released the stale lookup"

    client.search_hook = block_owner_lookup
    outcome = {}

    def owner():
        try:
            outcome["run"] = _consume(sessions, client)
        except BaseException as error:  # pragma: no cover - surfaced via assertion below
            outcome["error"] = error

    stale_owner = threading.Thread(target=owner)
    owner_thread["thread"] = stale_owner
    stale_owner.start()
    assert at_stale_lookup.wait(timeout=10), "owner never reached the post-claim lookup"
    claim_a = _claim_row(engine, key)
    assert claim_a is not None and claim_a[0] and claim_a[1] is None and claim_a[2] is None

    # A 卡在陈旧 lookup 内（心跳间隔为 TTL/3，默认 20s，不会在测试窗口内续租）。
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE mlflow_run_claims SET claimed_at = ? WHERE key = ?",
            (time.time() - mlflow_score_runs.CLAIM_TTL_S - 1, key))
    run_b = _consume(sessions, client)
    claim_b = _claim_row(engine, key)
    assert claim_b is not None and claim_b[0] not in (None, claim_a[0])
    assert claim_b[1] == run_b.info.run_id and claim_b[2] is None
    assert client.create_calls == 1, "B should be the only creator"
    assert [run.info.run_id for run in client.runs[key]] == [run_b.info.run_id]

    release_stale_lookup.set()
    stale_owner.join(timeout=30)
    assert not stale_owner.is_alive()
    assert "error" not in outcome, f"stale owner failed: {outcome.get('error')!r}"
    assert outcome["run"].info.run_id == run_b.info.run_id
    assert client.create_calls == 1, "the stale owner must not call create_run"
    assert len(client.created) == 1
    assert _claim_row(engine, key) == claim_b, "the stale owner must not touch B's recorded claim"
    assert [run.info.run_id for run in client.runs[key]] == [run_b.info.run_id]


@pytest.mark.parametrize("error", [TimeoutError("mlflow create timed out"), ValueError("invalid response")])
def test_uncertain_create_reconciles_without_duplicate_run(business_db, monkeypatch, error):
    """create 结果未知时保留 pending claim：只按 key 对账，恢复可见后回写原 Run。"""
    engine, sessions = business_db
    monkeypatch.setattr(mlflow_score_runs, "WAIT_DEADLINE_S", 0.4)
    monkeypatch.setattr(mlflow_score_runs, "POLL_INTERVAL_S", 0.05)
    key = _identity("tenant-a", "sub_1", SNAPSHOT, SCORE)[1]
    client = FakeClient(raise_after_create=error)
    with pytest.raises(type(error)):
        _consume(sessions, client)
    assert client.create_calls == 1
    assert len(client.created) == 1
    run_id = client.created[0].info.run_id
    owner, recorded, pending = _claim_row(engine, key)
    assert owner and recorded is None and pending is not None

    # 远端已保存 Run，但接下来的查询暂时看不到它：对账期间不得再次 create。
    client.hidden_lookups = 10 ** 9
    with pytest.raises(TimeoutError):
        _consume(sessions, client)
    assert client.create_calls == 1, "pending reconciliation must never create another run"
    assert _claim_row(engine, key) == (owner, None, pending)
    assert [run.info.run_id for run in client.runs[key]] == [run_id]

    # 本次 consume 的首次 lookup 仍为空，随后恢复可见：走对账回写并清空 pending_since。
    client.hidden_lookups = 1
    recovered = _consume(sessions, client)
    assert recovered.info.run_id == run_id
    assert client.create_calls == 1
    assert len(client.created) == 1
    assert [run.info.run_id for run in client.runs[key]] == [run_id]
    assert _claim_row(engine, key) == (owner, run_id, None)


def test_failed_writeback_preserves_remote_run(business_db, monkeypatch):
    """远端已创建，本地首次回写失败且查询暂不可见，也只能对账。"""
    engine, sessions = business_db
    client = FakeClient()
    key = _identity("tenant-a", "sub_1", SNAPSHOT, SCORE)[1]

    def fail_writeback(*args):
        raise OSError("registry write failed")

    with monkeypatch.context() as fault:
        fault.setattr(mlflow_score_runs, "_record_claim", fail_writeback)
        with pytest.raises(OSError, match="registry write failed"):
            _consume(sessions, client)

    # 即使租期过去，前两次查询为空也不能触发第二次 create。
    with engine.begin() as connection:
        connection.exec_driver_sql("UPDATE mlflow_run_claims SET claimed_at = 0 WHERE key = ?", (key,))
    monkeypatch.setattr(mlflow_score_runs, "POLL_INTERVAL_S", 0.01)
    client.hidden_lookups = 2
    recovered = _consume(sessions, client)
    assert client.create_calls == 1
    assert recovered.info.run_id == client.created[0].info.run_id
    assert _claim_row(engine, key)[1:] == (recovered.info.run_id, None)


def test_permission_denied_allows_create_after_access_restored(business_db, monkeypatch):
    from mlflow.exceptions import RestException

    engine, sessions = business_db
    client = FakeClient()
    key = _identity("tenant-a", "sub_1", SNAPSHOT, SCORE)[1]

    def deny(*args, **kwargs):
        raise RestException({"error_code": "PERMISSION_DENIED", "message": "write denied"})

    with monkeypatch.context() as fault:
        fault.setattr(client, "create_run", deny)
        with pytest.raises(RestException):
            _consume(sessions, client)
    assert _claim_row(engine, key) is None
    run = _consume(sessions, client)
    assert _consume(sessions, client).info.run_id == run.info.run_id
    assert client.create_calls == 1
