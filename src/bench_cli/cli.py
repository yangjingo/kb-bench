"""kb-bench CLI 入口：数据集交付 + 评测网格（Dataset × Agent × KB × Model）。

数据集交付（使用方四步，简化路径）：
  kb-bench info                                  数据集基本信息 + codehub 下载地址
  kb-bench download --repo <codehub-url>          从 codehub 拉取数据集仓库
  kb-bench validate results.jsonl -d <spec>       校验 metrics 提交格式
  kb-bench submit results.jsonl --model --harness 提交网站榜单（服务端重算指标）
  kb-bench upload-questions                       原始题目导入网站体验场题库

评测网格（进阶，参数语义对齐 harbor / evalscope）：
  - harbor    run -d <dataset@version> -a <agent> -m <model>；--job-name/-o、--print-config
  - evalscope --model/--model-id/--model-args/--api-url/--api-key、--limit(int|float%)、
              --work-dir(outputs/{ts})、--use-cache(续跑)、--dry-run

三轴：
  -a/--agent   执行器：agentic-rag / kb-qa（内置）或 claude-code / opencode / pi / dsh（harness CLI）
  --kb         知识源：local / weknora / none（--kb-args 透传构造参数）
  -m/--model   模型：harness 经 CLI 模板注入；内置 agent 覆盖 DSPy LM

用法示例：
  kb-bench run -a claude-code -m MiniMax-M3.1-Flash --kb none --limit 5
  kb-bench run -d knowledge@v0.1.1 -a kb-qa --kb weknora -m deepseek-v4-pro --limit 10
  kb-bench run -a agentic-rag --kb local --limit 3 --print-config
  kb-bench run --use-cache outputs/<job>          # 续跑
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from .evalsets import discover_evalsets, resolve_dataset
from .dataset import collect_info, download, submit_results, upload_questions, validate_results
from .dataset import admin_list, admin_review
from .suts import (
    HARNESS_SLUGS,
    KB_CHOICES,
    ModelConfig,
    agent_choices,
    build_agent,
    build_kb,
    harness_env_var,
    is_harness,
)


def _slug(s: str) -> str:
    """文件/目录名安全 slug。"""
    return re.sub(r"[^\w.-]+", "-", (s or "").strip().strip("-/")) or "default"


def parse_kv(spec: str) -> dict:
    """evalscope 语义的 key=value 解析：逗号/空格分隔，或整体 JSON。"""
    spec = (spec or "").strip()
    if not spec:
        return {}
    if spec.startswith("{"):
        return json.loads(spec)
    out: dict = {}
    for tok in re.split(r"[,\s]+", spec):
        if not tok:
            continue
        k, _, v = tok.partition("=")
        out[k] = v
    return out


def _print_table(headers: list[str], rows: list[list]) -> None:
    widths = [max(len(h), *(len(str(r[i])) for r in rows)) if rows else len(h) for i, h in enumerate(headers)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*headers))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print(fmt.format(*[str(c) for c in r]))


def _harness_rows() -> list[dict]:
    from src.harness.registry import resolve_harness

    out, seen = [], set()
    for slug, key in HARNESS_SLUGS.items():
        if key in seen:
            continue
        seen.add(key)
        mode, path = resolve_harness(key)
        out.append({
            "slug": slug, "harness": key, "mode": mode,
            "cli": os.path.basename(path) if path else "-",
            "env": harness_env_var(key),
        })
    return out


def cmd_list(args: argparse.Namespace) -> None:
    agents = [{"agent": a, "type": "harness-cli" if is_harness(a) else "builtin"} for a in agent_choices()]
    kbs = [{"kb": k, "type": {"local": "retrieval+qa", "weknora": "qa", "none": "-"}[k]} for k in KB_CHOICES]
    if args.json:
        print(json.dumps(
            {"evalsets": discover_evalsets(), "agents": agents, "kbs": kbs, "harnesses": _harness_rows()},
            ensure_ascii=False, indent=2,
        ))
        return
    print("评测集（kb-bench run -d <track@version|path>）：\n")
    _print_table(["track", "version", "path"],
                 [[e["track"], e["version"], e["path"]] for e in discover_evalsets()])
    print("\nAgent（执行器，-a）：\n")
    _print_table(["agent", "type"], [[a["agent"], a["type"]] for a in agents])
    print("\nKB（知识源，--kb + --kb-args）：\n")
    _print_table(["kb", "type"], [[k["kb"], k["type"]] for k in kbs])
    print("\nHarness（环境变量覆盖 → 系统 PATH → npm node_modules）：\n")
    _print_table(["slug", "harness", "mode", "cli", "env 覆盖"],
                 [[h["slug"], h["harness"], h["mode"], h["cli"], h["env"]] for h in _harness_rows()])


def cmd_probe(args: argparse.Namespace) -> None:
    from src.harness.probe import probe_harness

    results = []
    for h in _harness_rows():
        r = probe_harness(h["harness"])
        results.append({**h, **r})
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return
    _print_table(
        ["slug", "mode", "installed", "version", "探测耗时"],
        [[r["slug"], r["mode"], "是" if r["installed"] else "否",
          r.get("version", "")[:40],
          f"{r['latency_ms']}ms" if r.get("latency_ms") is not None else "-"] for r in results],
    )


def build_run_config(args: argparse.Namespace) -> dict:
    """把 CLI 参数整理为一份完整运行配置（harbor config.json 语义）。"""
    ds = resolve_dataset(args.dataset)
    model_cfg = ModelConfig(
        model=args.model, model_id=args.model_id or _slug(args.model).rstrip("-"),
        api_url=args.api_url, api_key=args.api_key, api_key_env=args.api_key_env,
        args=parse_kv(args.model_args),
    )
    return {
        "dataset": {"spec": args.dataset or "(default)", "path": ds["path"],
                    "track": ds["track"], "version": ds["version"]},
        "agent": args.agent,
        "kb": {"name": args.kb, "args": parse_kv(args.kb_args)},
        "model": model_cfg.as_dict(),
        "limit": args.limit,
        "ids": [s for s in (args.ids or "").split(",") if s],
        "filters": parse_kv_list(args.filter),
        "agent_args": {"top_k": args.top_k, "max_steps": args.max_steps},
        "timeout": args.timeout,
        "all_status": args.all_status,
        "no_resume": args.no_resume,
        "use_mlflow": not args.no_mlflow,
        "debug": args.debug,
    }


def parse_kv_list(spec: str) -> dict:
    """--filter difficulty=L1,strategy=C1 → {"difficulty": "L1", ...}。"""
    return parse_kv(spec)


def cmd_info(args: argparse.Namespace) -> None:
    info = collect_info(args.dataset)
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return
    print(f"数据集: {info['track']} @ {info['version']}")
    print(f"路径:   {info['path']}")
    s = info["stats"]
    print(f"题数:   ACCEPTED {s['accepted']} / 全部 {s['total']}")
    print(f"难度:   {s['by_difficulty']}")
    print(f"策略:   {s['by_strategy']}")
    print(f"题型:   {s['by_type']}")
    if info.get("manifest"):
        m = info["manifest"]
        if m.get("sha256"):
            print(f"manifest sha256: {m['sha256'][:16]}…")
    print(f"\n下载（codehub）: {info['codehub'] or '（无 remote）'}")
    print(f"  $ {info['download']}")
    print(f"数据位置: benchmark/{info['track']}/versions/{info['version']}/evalset.jsonl")


def cmd_download(args: argparse.Namespace) -> None:
    out = download(args.repo, target_dir=args.target_dir, depth=not args.full)
    print(f"[download] {out['action']} → {out['dir']}")
    print(out["output"][-500:])


def cmd_upload_questions(args: argparse.Namespace) -> None:
    out = upload_questions(args.dataset, args.api, args.token, mode=args.mode, dry_run=args.dry_run)
    if out.get("dry_run"):
        print(f"[upload-questions] dry-run：将向 {out['api']} 上传 {out['count']} 题")
        print(json.dumps(out["preview"], ensure_ascii=False, indent=2)[:800])
        return
    print(f"[upload-questions] {out['dataset']}")
    print(f"  → {out['api']}/api/v1/questions/bulk  mode={out['mode']}")
    print(f"  题库现有 {out['bank_size']} 题，本次导入 {out['imported']} 题")


def cmd_validate(args: argparse.Namespace) -> None:
    out = validate_results(args.results, spec=args.dataset)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return
    print(f"[validate] {out['file']}  行数={out['rows']}")
    for e in out["errors"]:
        print(f"  ✗ {e}")
    for w in out["warnings"]:
        print(f"  ⚠ {w}")
    if out["valid"]:
        p = out["preview"]
        print(f"  ✓ 格式合法：total={p['total']} passed={p['passed']} overall={p['overall']} retrieval_hit={p['retrieval_hit']}")
    else:
        sys.exit(1)


def cmd_submit(args: argparse.Namespace) -> None:
    out = submit_results(
        args.results, model=args.model, harness=args.harness, api=args.api, token=args.token,
        spec=args.dataset, note=args.note, config_desc=args.config_desc,
        verified=args.verify, dry_run=args.dry_run,
    )
    if not out.get("ok"):
        print(f"[submit] 校验失败，未提交：")
        for e in out.get("errors", []):
            print(f"  ✗ {e}")
        sys.exit(1)
    if out.get("dry_run"):
        print(f"[submit] dry-run：将向 {out['api']} 提交 {out['results_total']} 题结果")
        print(json.dumps(out["payload_preview"], ensure_ascii=False, indent=2)[:900])
        print(f"  预览指标: overall={out.get('overall')} retrieval_hit={out.get('retrieval_hit')}")
        return
    r = out["response"]
    print(f"[submit] {args.model} × {args.harness} → {r.get('id')}")
    print(f"  overall={r.get('overall')} retrieval_hit={r.get('retrieval_hit')} "
          f"passed={r.get('passed')}/{r.get('total')} status={r.get('status')}")
    if r.get("submission_status") == "pending":
        print("  ⏳ 待管理员核实后进入真实榜单（kb-bench admin review <id> verify）")


def cmd_admin_list(args: argparse.Namespace) -> None:
    out = admin_list(args.api, args.token, status=args.status)
    print(f"[admin] status={out['status']} count={out['count']}")
    if not out["items"]:
        print("  （无记录）")
        return
    _print_table(
        ["id", "evalset", "overall", "retrieval_hit", "date", "note"],
        [[i["id"], i["evalset_version"], i["overall"], i["retrieval_hit"],
          i["date"] or "-", (i["note"] or "-")[:30]] for i in out["items"]],
    )


def cmd_admin_review(args: argparse.Namespace) -> None:
    out = admin_review(args.api, args.token, args.submission_id, args.action)
    label = "✓ 已核实放行（进入真实榜单）" if args.action == "verify" else "✗ 已拒绝（不进榜单，记录保留）"
    print(f"[admin] {out['id']}: {label}")


def apply_selectors(rows: list[dict], cfg: dict) -> list[dict]:
    """--ids / --filter / --limit（int=前 N，float(0,1]=前 N%，evalscope 语义）。"""
    if cfg["ids"]:
        want = set(cfg["ids"])
        rows = [r for r in rows if r["id"] in want]
    for k, v in (cfg["filters"] or {}).items():
        rows = [r for r in rows if str(r.get(k, "")) == v]
    limit = cfg["limit"]
    if limit:
        if isinstance(limit, float) and 0 < limit < 1:
            rows = rows[: max(1, int(len(rows) * limit))]
        else:
            rows = rows[: int(limit)]
    return rows


def default_job_name(cfg: dict) -> str:
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    model = cfg["model"].get("model_id") or "default"
    return f"{cfg['dataset']['track']}{cfg['dataset']['version']}-{cfg['agent']}-{cfg['kb']['name']}-{model}-{ts}"


def cmd_run(args: argparse.Namespace) -> None:
    from src.harness.metrics import evaluate_item
    from src.harness.report import write_report

    if args.use_cache:
        _restore_cached_config(args)  # 续跑以 job 目录 config.json 为准，避免 meta 错乱
    cfg = build_run_config(args)
    if args.print_config:
        print(json.dumps(cfg, ensure_ascii=False, indent=2))
        return

    job_name = args.job_name or default_job_name(cfg)
    work_dir = Path(args.work_dir) if args.work_dir else Path("outputs") / job_name
    results_path = work_dir / "results.jsonl"
    cfg["job"] = {"name": job_name, "work_dir": str(work_dir)}

    # 评测集装载 + 维度选择
    rows_in = load_evalset_checked(cfg)
    if args.dry_run:
        print(json.dumps({**cfg, "selected": len(rows_in)}, ensure_ascii=False, indent=2))
        print(f"[dry-run] 不执行评测；将写入 {work_dir}/")
        return

    done: dict[str, dict] = {}
    if results_path.exists() and not args.no_resume:
        with open(results_path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    done[r["id"]] = r
    todo = [r for r in rows_in if r["id"] not in done]
    print(f"[eval] agent={cfg['agent']} kb={cfg['kb']['name']} model={cfg['model'].get('model_id') or '(default)'}")
    print(f"[eval] dataset={cfg['dataset']['path']} selected={len(rows_in)} done={len(done)} todo={len(todo)}")
    print(f"[eval] job={work_dir}")
    work_dir.mkdir(parents=True, exist_ok=True)
    with open(work_dir / "config.json", "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    if not todo:
        print("[eval] 全部已跑过（--no-resume 重跑，或换 --job-name）")

    kb = build_kb(cfg["kb"]["name"], cfg["kb"]["args"])
    agent = build_agent(
        cfg["agent"], kb,
        model_cfg=ModelConfig(**{k: v for k, v in cfg["model"].items() if k in ModelConfig.__dataclass_fields__}),
        top_k=cfg["agent_args"]["top_k"], max_steps=cfg["agent_args"]["max_steps"],
        timeout=cfg["timeout"], use_mlflow=cfg["use_mlflow"],
    )
    print(f"[agent] {agent.describe_line()}", flush=True)

    results = list(done.values())
    for i, item in enumerate(todo, 1):
        t0 = time.time()
        try:
            out = agent.answer(item["question"])
        except Exception as e:  # noqa: BLE001
            out = {"answer": "", "steps": 0, "queries": [item["question"]],
                   "chunk_ids": [], "evidences": [], "error": str(e)[:200]}
        if cfg["debug"]:
            print(f"[debug] {item['id']} → {str(out.get('answer', ''))[:120]!r}", flush=True)
        ans = out.get("answer", "")
        row = {
            "id": item["id"],
            "strategy": item.get("strategy"),
            "difficulty": item.get("difficulty"),
            "question_type": item.get("question_type"),
            "domain": item.get("domain"),
            "sub_domain": item.get("sub_domain"),
            "question": item["question"],
            "ref_answer": item.get("answer"),
            "pred_answer": ans,
            "steps": out.get("steps", 1),
            "queries": out.get("queries", [item["question"]]),
            "chunk_ids": out.get("chunk_ids", []),
            "latency_s": round(time.time() - t0, 2),
            "error": out.get("error", ""),
            "metrics": evaluate_item(ans, item, out.get("evidences", [])),
        }
        row["pass"] = row["metrics"]["pass"]  # 平铺 pass（网站提交格式；metrics 保留细项）
        results.append(row)
        with open(results_path, "w", encoding="utf-8", newline="\n") as f:
            for r in results:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        flag = "PASS" if row["metrics"]["pass"] else "FAIL"
        print(f"[{i}/{len(todo)}] {row['id']} {flag} {row['latency_s']}s", flush=True)

    report_rows = []
    for r in results:
        if r["id"] not in {x["id"] for x in rows_in}:
            continue
        if not r.get("strategy"):
            r["strategy"] = r["id"].split("-")[0].upper()
        if r["metrics"].get("insufficient"):
            r["metrics"]["injected_values"] = []
        report_rows.append(r)
    meta = {
        "title": f"{agent.label()} 评测报告",
        "baseline": agent.describe_line(),
        "evalset": cfg["dataset"]["path"],
        "accepted_only": not cfg["all_status"],
    }
    if cfg["agent"] == "agentic-rag":
        meta.update(top_k=cfg["agent_args"]["top_k"], max_steps=cfg["agent_args"]["max_steps"])
    report_path = write_report(str(work_dir), report_rows, meta)
    print(f"[report] {report_path}")


def _restore_cached_config(args: argparse.Namespace) -> None:
    """--use-cache 续跑：从 job 目录 config.json 回填三轴配置（CLI 同名轴以缓存为准）。"""
    cache_cfg = Path(args.use_cache) / "config.json"
    if not cache_cfg.is_file():
        return
    saved = json.loads(cache_cfg.read_text(encoding="utf-8"))
    if saved.get("job", {}).get("name"):
        args.job_name = saved["job"]["name"]
    args.dataset = saved["dataset"]["spec"] if saved["dataset"]["spec"] != "(default)" else ""
    args.agent = saved["agent"]
    args.kb = saved["kb"]["name"]
    args.kb_args = json.dumps(saved["kb"]["args"], ensure_ascii=False) if saved["kb"]["args"] else ""
    m = saved["model"]
    args.model = m.get("model", "")
    args.model_id = m.get("model_id", "")
    args.api_url = m.get("api_url", "")
    args.api_key = ""
    args.api_key_env = m.get("api_key_env", "")
    args.model_args = json.dumps(m.get("args", {}), ensure_ascii=False) if m.get("args") else ""
    args.limit = saved.get("limit") or 0
    args.ids = ",".join(saved.get("ids") or [])
    args.filter = ",".join(f"{k}={v}" for k, v in (saved.get("filters") or {}).items())
    args.top_k = saved["agent_args"]["top_k"]
    args.max_steps = saved["agent_args"]["max_steps"]
    args.timeout = saved.get("timeout", 180)


def load_evalset_checked(cfg: dict) -> list[dict]:
    from .evalsets import load_evalset

    rows = load_evalset(cfg["dataset"]["path"], accepted_only=not cfg["all_status"])
    return apply_selectors(rows, cfg)


def cmd_report(args: argparse.Namespace) -> None:
    from src.harness.report import write_report

    results_path = Path(args.results)
    rows = []
    with open(results_path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                if r.get("metrics"):
                    rows.append(r)
    if not rows:
        sys.exit(f"[report] {results_path} 中没有可用的评测结果行")
    out_dir = Path(args.out_dir) if args.out_dir else results_path.parent
    name = results_path.name
    suffix = name[len("results"):-len(".jsonl")] if name.startswith("results") and name.endswith(".jsonl") \
        else f"-{results_path.stem}"
    report_rows = []
    for r in rows:
        if not r.get("strategy"):
            r["strategy"] = r["id"].split("-")[0].upper()
        if r["metrics"].get("insufficient"):
            r["metrics"]["injected_values"] = []
        report_rows.append(r)
    meta = {
        "title": args.title or f"评测报告（{name}）",
        "evalset": "(来自 results 文件)",
        "baseline": "results 重放（SUT 见同目录 config.json）",
    }
    print(f"[report] {write_report(str(out_dir), report_rows, meta, suffix=suffix)}")


def main(argv: list[str] | None = None) -> None:
    # 统一配置来源：.env → 进程环境（真实环境变量优先）
    from src.harness.paths import load_env_file

    load_env_file()
    ap = argparse.ArgumentParser(
        prog="kb-bench",
        description=(
            "kb-bench：数据集交付 CLI（info/download/validate/submit/upload-questions）"
            " + 评测网格 run（评测集 × Agent × KB × Model，参数语义对齐 harbor / evalscope）"
        ),
    )
    sub = ap.add_subparsers(dest="command", required=True)

    p_info = sub.add_parser("info", help="数据集基本信息（版本/题数/统计 + codehub 下载地址）")
    p_info.add_argument("-d", "--dataset", default="", dest="dataset", help="track@version 或路径（默认 knowledge 最新版）")
    p_info.add_argument("--json", action="store_true")
    p_info.set_defaults(func=cmd_info)

    p_dl = sub.add_parser("download", help="从 codehub clone/pull 数据集仓库")
    p_dl.add_argument("--repo", default="", help="codehub 地址（git remote url）")
    p_dl.add_argument("--dir", default="", dest="target_dir", help="目标目录（默认取仓库名）")
    p_dl.add_argument("--full", action="store_true", help="完整 clone（默认 --depth 1）")
    p_dl.set_defaults(func=cmd_download)

    p_uq = sub.add_parser("upload-questions", help="上传原始题目到网站体验场题库")
    p_uq.add_argument("-d", "--dataset", default="", dest="dataset")
    p_uq.add_argument("--api", default=os.environ.get("KB_SITE_API", ""), help="网站地址（如 http://localhost:8000）")
    p_uq.add_argument("--token", default=os.environ.get("KB_API_TOKEN", "dev-token"), help="X-Api-Token（默认 dev-token）")
    p_uq.add_argument("--mode", choices=["merge", "replace"], default="merge", help="merge=按 id 合并（默认）；replace=清空重导")
    p_uq.add_argument("--all-status", action="store_true", help="含非 ACCEPTED 题目")
    p_uq.add_argument("--dry-run", action="store_true")
    p_uq.set_defaults(func=cmd_upload_questions)

    p_val = sub.add_parser("validate", help="校验评测结果是否符合网站 metrics 提交格式")
    p_val.add_argument("results", help="results .jsonl 路径（每行至少含 id 与布尔 pass）")
    p_val.add_argument("-d", "--dataset", default="", dest="dataset", help="评测集（用于 id 对照，可选）")
    p_val.add_argument("--json", action="store_true")
    p_val.set_defaults(func=cmd_validate)

    p_sub = sub.add_parser("submit", help="评测结果提交网站榜单（POST /api/v1/submissions）")
    p_sub.add_argument("results", help="results .jsonl 路径")
    p_sub.add_argument("--model", required=True, help="模型名（榜单展示）")
    p_sub.add_argument("--harness", required=True, help="Harness 名（榜单展示）")
    p_sub.add_argument("-d", "--dataset", default="", dest="dataset", help="评测集（取版本与 sha256；缺省读 job 目录 config.json）")
    p_sub.add_argument("--api", default=os.environ.get("KB_SITE_API", ""), help="网站地址")
    p_sub.add_argument("--token", default=os.environ.get("KB_API_TOKEN", "dev-token"))
    p_sub.add_argument("--note", default="", help="提交备注")
    p_sub.add_argument("--config-desc", default="", dest="config_desc", help="配置描述（如 top_k=3,max_steps=3）")
    p_sub.add_argument("--verify", action="store_true",
                       help="管理员直达核实态（默认 pending，需管理员核实后才进真实榜单）")
    p_sub.add_argument("--dry-run", action="store_true")
    p_sub.set_defaults(func=cmd_submit)

    p_admin = sub.add_parser("admin", help="管理员：核实待审提交（pending → 榜单）")
    admin_sub = p_admin.add_subparsers(dest="admin_command", required=True)

    p_adm_list = admin_sub.add_parser("list", help="列出提交（默认 pending 待核实）")
    p_adm_list.add_argument("--api", default=os.environ.get("KB_SITE_API", ""))
    p_adm_list.add_argument("--token", default=os.environ.get("KB_API_TOKEN", "dev-token"))
    p_adm_list.add_argument("--status", default="pending",
                            choices=["pending", "verified", "rejected", "all"])
    p_adm_list.set_defaults(func=cmd_admin_list)

    p_adm_review = admin_sub.add_parser("review", help="核实单条：verify=放行进榜单 / reject=拒绝")
    p_adm_review.add_argument("submission_id", help="提交 id（model__harness）")
    p_adm_review.add_argument("action", choices=["verify", "reject"])
    p_adm_review.add_argument("--api", default=os.environ.get("KB_SITE_API", ""))
    p_adm_review.add_argument("--token", default=os.environ.get("KB_API_TOKEN", "dev-token"))
    p_adm_review.set_defaults(func=cmd_admin_review)

    p_list = sub.add_parser("list", help="列出评测集、Agent/KB 轴与 harness 状态")
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=cmd_list)

    p_probe = sub.add_parser("probe", help="探测各 harness CLI 可达性")
    p_probe.add_argument("--json", action="store_true")
    p_probe.set_defaults(func=cmd_probe)

    p_run = sub.add_parser("run", help="评测：-d 评测集 -a 执行器 --kb 知识源 -m 模型")
    p_run.add_argument("-d", "--dataset", "--evalset", default="", dest="dataset",
                       help="评测集：track@version（如 knowledge@v0.1.1）或路径；默认 knowledge 最新版")
    p_run.add_argument("-a", "--agent", "--sut", default="agentic-rag", dest="agent",
                       choices=agent_choices(),
                       help="执行器：agentic-rag / kb-qa（内置）或 harness CLI（claude-code/opencode/pi/dsh）")
    p_run.add_argument("--kb", default="local", choices=KB_CHOICES, help="知识源（默认 local）")
    p_run.add_argument("--kb-args", default="", help="KB 构造参数 kv/json（如 kb_root=... 或 {\"kb_id\":\"x\"}）")
    p_run.add_argument("-m", "--model", default="", help="模型 id（harness 经 CLI 模板注入；内置 agent 覆盖 LM）")
    p_run.add_argument("--model-id", default="", help="模型别名（报告展示用，默认取 model 末段）")
    p_run.add_argument("--api-url", default="", help="OpenAI 兼容网关（仅内置 agent 需要）")
    p_run.add_argument("--api-key", default="", help="网关 API Key（或 --api-key-env 读环境变量）")
    p_run.add_argument("--api-key-env", default="", help="从环境变量读 API Key 的名字")
    p_run.add_argument("--model-args", default="", help="生成参数 kv/json（如 temperature=0.2）")
    p_run.add_argument("--limit", type=float, default=0, help="前 N 条（int）或前 N%%（0<float<1）")
    p_run.add_argument("--ids", default="", help="只跑指定 id（逗号分隔）")
    p_run.add_argument("--filter", default="", help="维度过滤 kv（如 difficulty=L1,strategy=C1）")
    p_run.add_argument("--top-k", type=int, default=3, help="agentic-rag 检索条数")
    p_run.add_argument("--max-steps", type=int, default=3, help="agentic-rag 最大检索步数")
    p_run.add_argument("--timeout", type=int, default=180, help="harness CLI 单题超时（秒）")
    p_run.add_argument("-o", "--work-dir", "--out-dir", default="", dest="work_dir",
                       help="输出目录（默认 outputs/<job-name>；已有 results.jsonl 自动续跑）")
    p_run.add_argument("--job-name", default="", help="job 名（默认 track-version-agent-kb-model-时间戳）")
    p_run.add_argument("--use-cache", default="", dest="use_cache", help="evalscope 语义：续跑已有 job 目录")
    p_run.add_argument("--no-resume", action="store_true", help="忽略已有 results 全量重跑")
    p_run.add_argument("--all-status", action="store_true", help="不过滤 ACCEPTED，全状态评测")
    p_run.add_argument("--no-mlflow", action="store_true", help="禁用 MLflow tracing（仅内置 agent）")
    p_run.add_argument("--dry-run", action="store_true", help="预检：只装载评测集打印配置，不执行")
    p_run.add_argument("--print-config", action="store_true", help="打印运行配置 JSON 后退出")
    p_run.add_argument("--debug", action="store_true", help="打印每题原始输出")
    p_run.set_defaults(func=cmd_run)

    p_report = sub.add_parser("report", help="从 results.jsonl 重新生成 Markdown 报告")
    p_report.add_argument("results", help="results .jsonl 路径")
    p_report.add_argument("--out-dir", default="")
    p_report.add_argument("--title", default="")
    p_report.set_defaults(func=cmd_report)

    args = ap.parse_args(argv)
    if args.command == "run" and args.use_cache:
        args.work_dir = args.use_cache  # evalscope --use-cache = 续跑已有 job 目录
    args.func(args)


if __name__ == "__main__":
    main()
