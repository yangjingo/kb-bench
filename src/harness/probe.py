"""三层可达性探测 + TTL 缓存（评测矩阵与网站共用）。

  1. probe_model_conn  → GET {base}/models（OpenAI 兼容），可达 + 网关是否上架该模型
  2. probe_harness     → which(cli) + `cli --version`（5s 超时）
  3. probe_all         → 组合矩阵 = model.ok AND (harness.mode == api OR installed)

模型网关配置由调用方注入（model_conns），本模块不读 .env，保持与网站解耦。
"""

import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

from .registry import HARNESS_CLI, resolve_harness
from .paths import child_env

TTL = 60
VERSION_TIMEOUT = 5
MODEL_TIMEOUT = 6

_CACHE: dict = {"data": None, "at": 0.0}


def probe_model_conn(key: str, base: str, api_key: str, scheme: str, model_id: str) -> dict:
    import urllib.request

    if not base or not api_key:
        return {"ok": False, "latency_ms": None, "error": "未配置网关（base/key 为空）"}
    req = urllib.request.Request(f"{base}/models", headers={"Authorization": f"{scheme} {api_key}"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=MODEL_TIMEOUT) as r:
            body = json.loads(r.read().decode("utf-8", errors="replace"))
        latency = round((time.perf_counter() - t0) * 1000)
        ids = {m.get("id") for m in body.get("data") or []}
        return {"ok": True, "latency_ms": latency, "model_listed": model_id in ids if ids else None, "error": ""}
    except Exception as e:
        return {"ok": False, "latency_ms": round((time.perf_counter() - t0) * 1000), "error": f"{type(e).__name__}: {e}"[:160]}


def probe_harness(key: str, cli: str | None = None) -> dict:
    del cli  # 解析统一走 resolve_harness（环境变量覆盖 → PATH → npm node_modules）
    _mode, path = resolve_harness(key)
    out: dict = {"mode": "api", "installed": False, "version": "", "latency_ms": None}
    if path:
        out["mode"] = "cli"
        out["installed"] = True
        t0 = time.perf_counter()
        try:
            r = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=VERSION_TIMEOUT, env=child_env())
            out["latency_ms"] = round((time.perf_counter() - t0) * 1000)
            first = ((r.stdout or r.stderr).strip().splitlines() or [""])[0]
            out["version"] = first[:80]
        except (subprocess.TimeoutExpired, OSError) as e:
            out["version"] = f"probe error: {type(e).__name__}"
    return out


def probe_all(
    model_conns: dict[str, dict],
    harness_keys: list[str],
    harness_cli: dict[str, str] | None = None,
    force: bool = False,
    *,
    cache_key: str | None = None,
) -> dict:
    """全量探测（并行 + TTL 缓存）。

    model_conns: {key: {"base","key","scheme","model_id"}}（调用方从网关配置组装）
    harness_keys: harness 键列表；harness_cli: key→cli 名（仅 cli 模式需要）
    """
    now = time.time()
    if not force and _CACHE["data"] and _CACHE.get("key") == cache_key and now - _CACHE["at"] < TTL:
        return _CACHE["data"]
    with ThreadPoolExecutor(max_workers=12) as ex:
        fm = {
            k: ex.submit(
                probe_model_conn, k, c.get("base", ""), c.get("key", ""), c.get("scheme", "Bearer"), c.get("model_id", "")
            )
            for k, c in model_conns.items()
        }
        fh = {k: ex.submit(probe_harness, k, (harness_cli or HARNESS_CLI).get(k)) for k in harness_keys}
        models_res = {k: f.result() for k, f in fm.items()}
        harness_res = {k: f.result() for k, f in fh.items()}

    combos = {}
    for m in model_conns:
        for h in harness_keys:
            combos[f"{m}|{h}"] = {
                "ok": bool(models_res[m]["ok"]),
                "mode": harness_res[h]["mode"],
                "harness_installed": harness_res[h]["installed"],
            }
    data = {
        "models": models_res,
        "harnesses": harness_res,
        "combos": combos,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "ttl": TTL,
    }
    _CACHE.update(data=data, at=now, key=cache_key)
    return data
