"""数据集交付 CLI 核心：基本信息 / codehub 下载 / 题库上传 / metrics 校验与提交。

面向评测提交方的四步工作流：
  1. info    数据集基本信息（版本/题数/统计 + codehub 地址 = git remote）
  2. download从 codehub clone/pull 数据集仓库
  3. validate校验评测结果是否符合网站 metrics 提交格式
  4. submit  结果 → POST /api/v1/submissions（服务端重算榜单指标）

附：upload-questions 把原始题目导入网站体验场题库（POST /api/v1/questions/bulk）。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import urllib.error
import urllib.request
from collections import Counter
from datetime import date
from pathlib import Path

from .evalsets import resolve_dataset


# ---------------------------------------------------------------- 基础读取


def _git(*args: str, cwd: str | Path | None = None) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or f"git {' '.join(args)} 失败")
    return out.stdout.strip()


def _stats(path: str | Path) -> dict:
    rows = [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
    accepted = [r for r in rows if r.get("status") in (None, "ACCEPTED")]
    return {
        "total": len(rows),
        "accepted": len(accepted),
        "by_difficulty": dict(Counter(r.get("difficulty", "-") for r in accepted)),
        "by_strategy": dict(Counter(r.get("strategy", "-") for r in accepted)),
        "by_type": dict(Counter(r.get("question_type", "-") for r in accepted)),
    }


def collect_info(spec: str = "") -> dict:
    """数据集基本信息：manifest + 统计 + codehub 地址（数据集随仓库分发）。"""
    ds = resolve_dataset(spec)
    ver_dir = Path(ds["path"]).parent
    info: dict = {**ds, "dir": str(ver_dir)}
    mpath = ver_dir / "manifest.json"
    if mpath.is_file():
        try:
            m = json.loads(mpath.read_text(encoding="utf-8"))
            info["manifest"] = {
                k: m.get(k)
                for k in ("name", "version", "description", "sha256", "stats", "gates", "known_issues")
                if m.get(k) is not None
            }
        except Exception:  # noqa: BLE001
            info["manifest"] = None
    info["stats"] = _stats(ds["path"])
    try:
        info["codehub"] = _git("remote", "get-url", "origin")
    except Exception:  # noqa: BLE001
        info["codehub"] = ""
    info["download"] = (
        f"git clone --depth 1 {info['codehub']}" if info["codehub"] else "（当前目录非 git 仓库，无 remote）"
    )
    return info


def download(repo: str, target_dir: str = "", depth: bool = True) -> dict:
    """从 codehub 拉取数据集仓库；目录已存在且是 git 仓库则 pull。"""
    if not repo:
        raise ValueError("--repo 不能为空（codehub 地址）")
    target = Path(target_dir) if target_dir else Path(repo.rstrip("/").rsplit("/", 1)[-1]).removesuffix(".git")
    if (target / ".git").is_dir():
        out = _git("pull", "--ff-only", cwd=target)
        return {"action": "pull", "dir": str(target), "output": out}
    args = ["clone", "--depth", "1"] if depth else ["clone"]
    out = _git(*args, repo, str(target))
    return {"action": "clone", "dir": str(target), "output": out}


# ---------------------------------------------------------------- 题库上传


def questions_from_evalset(path: str | Path, accepted_only: bool = True) -> list[dict]:
    """evalset.jsonl → 网站题库条目（与 website seed.load_bank 同构 + 版本标记）。"""
    version = Path(path).parent.name
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if accepted_only and r.get("status") not in (None, "ACCEPTED"):
            continue
        ev = r.get("evidence") or []
        evidence_text = "\n".join(
            f"[§{e.get('section', '')}] {e.get('verbatim', '')}" for e in ev if isinstance(e, dict)
        )
        out.append({
            "id": r["id"],
            "q": r["question"],
            "ref": r.get("answer", ""),
            "level": r.get("difficulty", "L1"),
            "type": r.get("question_type", "fact"),
            "domain": r.get("sub_domain", ""),
            "metric": r.get("metric", ""),
            "evidence_text": evidence_text or r.get("answer", ""),
            "evalset_version": version,
        })
    return out


def _post(url: str, payload: dict, token: str, timeout: int = 30) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Api-Token": token},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}") from e


def _get(url: str, token: str, timeout: int = 30) -> dict:
    req = urllib.request.Request(url, headers={"X-Api-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}") from e


def admin_list(api: str, token: str, status: str = "pending") -> dict:
    if not api:
        raise ValueError("--api 不能为空（网站地址）")
    return _get(f"{api.rstrip('/')}/api/v1/admin/submissions?status={status}", token)


def admin_review(api: str, token: str, submission_id: str, action: str) -> dict:
    """管理员核实：action = verify（放行进榜单）| reject（拒绝）。"""
    if action not in ("verify", "reject"):
        raise ValueError("action 必须是 verify 或 reject")
    if not api:
        raise ValueError("--api 不能为空（网站地址）")
    return _post(f"{api.rstrip('/')}/api/v1/admin/submissions/{submission_id}/{action}", {}, token)


def upload_questions(spec: str, api: str, token: str, mode: str = "merge", dry_run: bool = False) -> dict:
    """原始题目 → 网站体验场题库。api 例：http://localhost:8000（不带 /api/v1）。"""
    ds = resolve_dataset(spec)
    questions = questions_from_evalset(ds["path"])
    payload = {"mode": mode, "questions": questions}
    if dry_run:
        return {"dry_run": True, "api": api, "count": len(questions), "preview": questions[:2]}
    if not api:
        raise ValueError("--api 不能为空（网站地址，如 http://localhost:8000）")
    resp = _post(f"{api.rstrip('/')}/api/v1/questions/bulk", payload, token)
    return {"api": api, "dataset": ds["path"], **resp}


# ---------------------------------------------------------------- metrics 校验与提交


def load_results(path: str | Path) -> list[dict]:
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _result_item(r: dict, idx: int) -> tuple[dict | None, list[str]]:
    """校验单行 → 网站提交格式（ResultItem 口径）；返回 (item, errors)。

    兼容三种写法：平铺 pass / pass_（pydantic 别名）/ metrics.pass 嵌套（kb-bench run 原生输出）。
    """
    errs: list[str] = []
    rid = r.get("id")
    if not rid or not isinstance(rid, str):
        errs.append(f"第{idx + 1}行缺少字符串 id")
    passed = r.get("pass", r.get("pass_"))
    if not isinstance(passed, bool) and isinstance(r.get("metrics"), dict):
        passed = r["metrics"].get("pass")
    if not isinstance(passed, bool):
        errs.append(f"第{idx + 1}行（{rid}）pass 必须是布尔")
    rh = r.get("retrieval_hit")
    if not isinstance(rh, bool) and isinstance(r.get("metrics"), dict):
        rh = r["metrics"].get("retrieval_hit")
    if rh is not None and not isinstance(rh, bool):
        errs.append(f"第{idx + 1}行（{rid}）retrieval_hit 必须是布尔或缺省")
    item = None
    if not errs:
        item = {
            "id": rid,
            "pass": passed,
            "retrieval_hit": rh,
            "difficulty": r.get("difficulty"),
            "question_type": r.get("question_type"),
        }
    return item, errs


def validate_results(results_path: str, spec: str = "") -> dict:
    """metrics 提交格式校验（网站 SubmissionIn/ResultItem 口径）。"""
    rows = load_results(results_path)
    errors: list[str] = []
    items: list[dict] = []
    for i, r in enumerate(rows):
        item, errs = _result_item(r, i)
        errors += errs
        if item:
            items.append(item)
    ids = [r.get("id") for r in rows]
    if len(ids) != len(set(ids)):
        errors.append("存在重复 id（同 id 只允许出现一次）")
    if not rows:
        errors.append("results 文件为空")
    evalset_ids: set[str] | None = None
    if spec:
        try:
            ds = resolve_dataset(spec)
            evalset_ids = {
                json.loads(l)["id"]
                for l in Path(ds["path"]).read_text(encoding="utf-8").splitlines()
                if l.strip() and json.loads(l).get("status") in (None, "ACCEPTED")
            }
        except Exception:  # noqa: BLE001
            pass
    unknown = (
        sorted(set(ids) - evalset_ids) if evalset_ids is not None and ids else []
    )
    passed = sum(1 for i in items if i["pass"])
    return {
        "file": str(results_path),
        "rows": len(rows),
        "valid": not errors,
        "errors": errors,
        "warnings": (
            [f"id 不在评测集 ACCEPTED 集合: {i}" for i in unknown[:10]] if unknown else []
        ),
        "preview": {
            "total": len(items),
            "passed": passed,
            "overall": round(passed / len(items), 4) if items else 0.0,
            "retrieval_hit": (
                round(sum(1 for i in items if i.get("retrieval_hit")) / len(items), 4) if items else 0.0
            ),
        },
    }


def _sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def submit_results(
    results_path: str,
    model: str,
    harness: str,
    api: str,
    token: str,
    spec: str = "",
    note: str = "",
    config_desc: str = "",
    verified: bool = False,
    dry_run: bool = False,
) -> dict:
    """results.jsonl → 网站榜单提交（POST /api/v1/submissions，服务端重算指标）。"""
    check = validate_results(results_path, spec=spec)
    if not check["valid"]:
        return {"ok": False, "stage": "validate", **check}
    items = []
    for r in load_results(results_path):
        item, _ = _result_item(r, 0)
        if item:
            items.append(item)
    evalset_path = ""
    version = spec or ""
    if spec:
        ds = resolve_dataset(spec)
        evalset_path, version = ds["path"], ds["version"]
    else:
        cfg = Path(results_path).parent / "config.json"  # job 目录里记录了数据集
        if cfg.is_file():
            c = json.loads(cfg.read_text(encoding="utf-8"))
            evalset_path = c.get("dataset", {}).get("path", "")
            version = c.get("dataset", {}).get("version", "") or version
    payload = {
        "model": model,
        "harness": harness,
        "evalset_version": version or "unknown",
        "config": config_desc,
        "date": date.today().isoformat(),
        "note": note,
        "sha256": _sha256(evalset_path) if evalset_path and Path(evalset_path).is_file() else "",
        "verified": verified,
        "results": items,
    }
    if dry_run:
        payload["results"] = payload["results"][:3]
        return {"ok": True, "dry_run": True, "api": api, "payload_preview": payload,
                "results_total": len(items), **check["preview"]}
    if not api:
        raise ValueError("--api 不能为空（网站地址，如 http://localhost:8000）")
    payload["results"] = items
    resp = _post(f"{api.rstrip('/')}/api/v1/submissions", payload, token)
    return {"ok": True, "api": api, "response": resp, **check["preview"]}
