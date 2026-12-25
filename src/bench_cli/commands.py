"""KB-Bench commands for evaluation, evidence and results."""

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

import yaml

from .artifacts import download_dataset, prepare_bundle, trace_secrets, upload_bundle, validate_bundle
from .dataset import _ver_key, collect_info
from .transport import Api, CliError, json_bytes, query, segment

PROFILES = ("smoke", "capability", "regression", "full")
DEFAULT_API = "http://127.0.0.1:8000"
PLAN_CONTEXT_FIELDS = ("dataset", "dataset_digest", "profile", "agent_config_id", "expected_trials",
                       "repeat_count", "repeat_seeds")


def reject(condition, message, *, code="INVALID_ARGUMENT", exit_code=2, details=None):
    if condition:
        raise CliError(exit_code, code, message, details=details)


def positive_int(value):
    number = int(value)
    reject(number <= 0, "必须是正整数")
    return number


def common(parser, *, visible=False):
    def help_for(description):
        return description if visible else argparse.SUPPRESS

    output = parser.add_mutually_exclusive_group()
    output.add_argument("--pretty", action="store_true", default=argparse.SUPPRESS,
                        help=help_for("缩进显示 JSON，默认输出单行 UTF-8 JSON"))
    output.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    parser.add_argument("--ascii", action="store_true", default=argparse.SUPPRESS, help=help_for("转义非 ASCII 字符"))
    parser.add_argument("--api", default=argparse.SUPPRESS, help=help_for("服务地址，也可用 KB_SITE_API"))
    parser.add_argument("--token", default=argparse.SUPPRESS, help=help_for("服务令牌，推荐用 KB_API_TOKEN"))


def paging(parser):
    parser.add_argument("--limit", type=positive_int, default=50, help="单页最大条数")
    parser.add_argument("--cursor", help="服务端返回的分页游标")


def config_flags(parser, *, default=None):
    parser.add_argument("-c", "--config", type=Path, default=default, help="AgentConfig YAML 或 JSON 文件")
    parser.add_argument("-d", "--dataset", default="", help="数据集及版本 track@version")
    parser.add_argument("--profile", choices=PROFILES, help="评测 Profile")


def add_command(commands, name, action, *, help):
    parser = commands.add_parser(name, help=help)
    common(parser)
    parser.set_defaults(action=action)
    return parser


def register(commands):
    doctor = add_command(commands, "doctor", command_doctor, help="检查服务、令牌和外部作答配置")
    config_flags(doctor, default=Path("agent.yaml"))
    doctor.set_defaults(filter="", repeat=None, idempotency_key=None)

    listing = add_command(commands, "list", command_list, help="列出冻结数据集及其可用 Profile")
    paging(listing)
    listing.add_argument("--detail", metavar="DATASET", help="查看单个数据集的详情")

    download = add_command(commands, "download", command_download, help="下载并校验冻结快照")
    download.add_argument("-d", "--dataset", default="")
    download.add_argument("--dir", dest="target_dir")
    download.add_argument("--dry-run", action="store_true")

    evaluate = add_command(commands, "eval", command_eval, help="预览或冻结外部计划，校验或提交证据")
    config_flags(evaluate)
    evaluate.add_argument("--filter", default="", help="capability 题目过滤条件")
    evaluate.add_argument("--idempotency-key", help="冻结计划或提交时使用的幂等键")
    evaluate.add_argument("--repeat", type=positive_int, help="同题重复运行次数，默认使用冻结配置")
    evaluate.add_argument("--execute", action="store_true", help="提交 --bundle 指定的证据并等待评分")
    mode = evaluate.add_mutually_exclusive_group()
    mode.add_argument("--bundle", type=Path, help="校验已有证据目录，搭配 --execute 提交")
    mode.add_argument("--plan-file", type=Path, help="冻结外部作答计划并保存到该文件")
    evaluate.add_argument("--timeout", type=positive_int, help="提交后的等待秒数，默认 180")
    progress = evaluate.add_mutually_exclusive_group()
    progress.add_argument("--progress", action="store_true", help="在 stderr 显示评分进度和等待重试提示")
    progress.add_argument("--quiet", dest="progress", action="store_false", help="隐藏评分进度，保留错误输出")

    bundle = add_command(commands, "bundle", command_bundle, help="将外部作答打包为证据目录")
    bundle.add_argument("results", nargs="?", help="逐题 results.jsonl，或产物计划对应的 reconciliation.json")
    bundle.add_argument("--plan", type=Path, help="eval --plan-file 生成的计划文件")
    bundle.add_argument("--out-dir", type=Path, help="新的证据目录")
    bundle.add_argument("--trace-template", type=Path, metavar="FILE", help="写出 Trace JSONL 模板")
    bundle.add_argument("--traces", type=Path, metavar="FILE", help="将本地记录的 Trace JSONL 转换并加入证据束")

    submission = add_command(commands, "submission", command_submission, help="查看状态、评分、审核或授权轨迹")
    submission.add_argument("submission_id", metavar="ID", help="提交 ID 或托管执行的 Evaluation ID")
    submission.add_argument("--section", choices=("all", "status", "score", "trace", "review"), default="all")
    submission.add_argument("--task", help="查看轨迹时指定题目 ID")
    submission.add_argument("--repeat-index", type=positive_int, help="定位该题的轮次")
    submission.add_argument("--format", choices=("json", "md"), default="json")
    submission.add_argument("--wait", action="store_true", help="等待评分完成")
    submission.add_argument("--timeout", type=positive_int, default=180, help="等待评分的秒数")
    submission.add_argument("--failed-only", action="store_true", help="托管评分附带失败题明细")
    submission.add_argument("--show-answers", action="store_true", help="授权后查看错题作答和标准答案")

    leaderboard = add_command(commands, "leaderboard", command_leaderboard, help="查询榜单，按评测条件取前 N 名")
    leaderboard.add_argument("--dataset")
    leaderboard.add_argument("--profile", choices=(*PROFILES, "certified"))
    leaderboard.add_argument("--board", help="多个条件分组时指定要查看的榜单组")
    leaderboard.add_argument("--top", type=positive_int, help="返回榜单前 N 名")
    leaderboard.add_argument("--verified-only", action="store_true", help="仅显示审核通过的条目")
    leaderboard.add_argument("--max-p95-ms", type=int, help=argparse.SUPPRESS)
    leaderboard.add_argument("--cost-currency", help=argparse.SUPPRESS)
    leaderboard.add_argument("--max-total-cost", type=float, help=argparse.SUPPRESS)
    paging(leaderboard)


def cli_api(args):
    return Api(args.api or DEFAULT_API, args.token)


def _response_id(data, field):
    reject(not _has_text(data.get(field)), f"服务未返回有效 {field}", code="INVALID_RESPONSE", exit_code=7)
    return data[field]


def _evaluation_path(evaluation):
    return "/evaluations/" + segment(evaluation)


def _dataset_path(dataset):
    reject(any(char in dataset for char in ("/", "\\", ":")) or Path(dataset).is_file(), "冻结评测集使用 track@version", code="LOCAL_DATASET")
    track, separator, version = dataset.partition("@")
    reject(not track or separator and (not version or "@" in version), "数据集使用 track@version", code="INVALID_DATASET")
    return "/datasets/" + segment(dataset)


def _dataset(api, value):
    reference = value or os.environ.get("KB_DEFAULT_DATASET", "")
    if reference:
        _dataset_path(reference)
        return reference if "@" in reference else _latest_dataset(api, reference)
    for track in ("knowledge", "demo950"):
        try:
            return _latest_dataset(api, track)
        except CliError as error:
            if error.code != "DATASET_NOT_FOUND":
                raise
    raise CliError(4, "DATASET_NOT_FOUND", "找不到可用的默认冻结评测集")


def _latest_dataset(api, track):
    versions = [item["version"] for item in _paged_items(api, "/datasets", track=track, status="frozen")
                if item.get("track") == track and item.get("status") == "frozen"
                and _has_text(item.get("version"))]
    reject(not versions, f"找不到已冻结的数据集 {track}", code="DATASET_NOT_FOUND", exit_code=4)
    return f"{track}@{max(versions, key=lambda version: (_ver_key(version), version))}"


def _items(data):
    items = data.get("items")
    reject(not isinstance(items, list) or not all(isinstance(item, dict) for item in items),
           "服务未返回有效的列表页", code="INVALID_RESPONSE", exit_code=7)
    return items


def _has_text(value):
    return isinstance(value, str) and bool(value)


def _paged_items(api, path, **params):
    cursor, visited = None, set()
    while True:
        page = api.get(query(path, **params, cursor=cursor, limit=50))
        yield from _items(page)
        cursor = page.get("next_cursor")
        if not cursor:
            return
        reject(not isinstance(cursor, str) or cursor in visited, "服务返回无效分页游标", code="INVALID_RESPONSE", exit_code=7)
        visited.add(cursor)


def command_list(args):
    api = cli_api(args)
    if args.detail:
        if Path(args.detail).is_file():
            return {"source": "local", **collect_info(args.detail)}
        return api.get(_dataset_path(_dataset(api, args.detail)))
    data = api.get(query("/datasets", status="frozen", limit=args.limit, cursor=args.cursor))
    items = _items(data)
    combinations = [
        {"dataset": item.get("dataset_id"), "dataset_digest": item.get("dataset_digest"), **profile}
        for item in items for profile in item.get("profiles") or ()
    ]
    result = {**data, "combinations": combinations,
              "profile_catalog_available": all("profiles" in item for item in items)}
    if not combinations and not result["profile_catalog_available"]:
        result.update(profile_candidates=list(PROFILES),
                      profile_hint="当前服务未发布组合目录。候选值仅供参考，使用 eval -d DATASET --profile PROFILE 预览校验。")
    return result


def command_download(args):
    api = cli_api(args)
    dataset = _dataset(api, args.dataset)
    return download_dataset(api.get(_dataset_path(dataset) + "/manifest"),
                            Path(args.target_dir or dataset.replace("@", "-")), dry_run=args.dry_run)


def _agent_config(path):
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        json_bytes(config)
    except (yaml.YAMLError, TypeError, ValueError, RecursionError):
        raise CliError(2, "INVALID_AGENT_CONFIG", "AgentConfig 应为可序列化的 YAML 或 JSON 对象") from None
    if (not isinstance(config, dict) or config.get("schema_version") != "agent_config/v2"
            or any(not isinstance(config.get(name), dict) for name in ("model", "harness"))):
        raise CliError(2, "INVALID_AGENT_CONFIG", "需要 agent_config/v2 及 model、harness 对象")
    _reject_credentials(config)
    reject(config["harness"].get("knowledge", []) != [], "请移除 Harness 配置中的 knowledge 字段",
           code="RETRIEVAL_REMOVED")
    return config


def _reject_credentials(config):
    if isinstance(config, dict):
        for key in config:
            reject(not isinstance(key, str), "AgentConfig 键必须是字符串", code="INVALID_AGENT_CONFIG")
            if key.lower().replace("-", "_") in {"api_key", "token", "password", "secret", "authorization", "cookie"}:
                raise CliError(2, "CONFIG_CONTAINS_CREDENTIAL", "AgentConfig 不接受内联凭据，请使用凭据引用")
        config = list(config.values())
    if isinstance(config, list):
        for value in config:
            _reject_credentials(value)


def _filters(raw):
    if not raw or raw.lstrip().startswith("{"):
        return json.loads(raw or "{}")
    pairs = [term.partition("=") for term in raw.split(",")]
    if any(not separator or not key.strip() or not value.strip() for key, separator, value in pairs):
        raise CliError(2, "INVALID_FILTER", "filter 使用 JSON 对象或 key=value")
    return {key.strip(): value.strip() for key, _, value in pairs}


def _create_plan(api, args, *, dry_run):
    config = _agent_config(args.config or Path("agent.yaml"))
    body = {"dataset": _dataset(api, args.dataset), "profile": args.profile or "smoke",
            "execution_mode": "external", "agent_config": config, "filters": _filters(args.filter)}
    if args.repeat is not None:
        body["repeat_count"] = args.repeat
    key = f"{args.idempotency_key}:plan" if args.idempotency_key and not dry_run else None
    result = api.post("/evaluations/plan", {**body, **({"dry_run": True} if dry_run else {})}, key=key)
    if "repeat_count" in body and result.get("repeat_count") != body["repeat_count"]:
        raise CliError(7, "REPEAT_NOT_CONFIRMED", "服务未确认指定的重复次数，请检查服务是否已更新")
    reject(result.get("execution_mode", "external") != "external", "服务未返回外部作答计划",
           code="INVALID_RESPONSE", exit_code=7)
    if dry_run:
        result.pop("plan_id", None)
        result.pop("tasks", None)
    else:
        _response_id(result, "plan_id")
    return {"dataset": body["dataset"], "profile": body["profile"], **result}


def command_eval(args):
    reject(args.repeat is not None and args.repeat > 20, "--repeat 最大为 20")
    reject(args.execute and not args.bundle, "--execute 只能提交已有证据目录", code="EXTERNAL_ONLY")
    reject(args.timeout is not None and not args.execute, "--timeout 用于提交后等待评分")
    if args.bundle:
        reject(args.config or args.dataset or args.profile or args.filter or args.repeat is not None,
               "证据目录已绑定评测配置，请只指定 --bundle 及是否提交")
        result = _submit(cli_api(args), args) if args.execute else validate_bundle(args.bundle)[2]
        return {"bundle": str(args.bundle), "valid": True, **result}

    if not args.plan_file:
        return _create_plan(cli_api(args), args, dry_run=True)
    reject(os.path.lexists(args.plan_file), "外部计划文件已存在", code="DESTINATION_EXISTS", exit_code=5)
    reject(not args.plan_file.parent.is_dir(), "外部计划文件的父目录不存在", code="FILE_NOT_FOUND", exit_code=4)
    plan = _create_plan(cli_api(args), args, dry_run=False)
    _write_jsonl(args.plan_file, plan, "外部计划文件已存在")
    return {**_fields(plan, PLAN_CONTEXT_FIELDS), "plan_id": plan["plan_id"], "plan_file": str(args.plan_file)}


def _write_jsonl(path, value, exists_message):
    try:
        with path.open("xb") as target:
            target.write(json_bytes(value) + b"\n")
    except FileExistsError:
        raise CliError(5, "DESTINATION_EXISTS", exists_message) from None


def _fields(data, names):
    return {field: data[field] for field in names if field in data}


def _wait_for_status(api, path, result, timeout, identity, *, completed, failed_code, label, progress=False,
                     status_field="status"):
    deadline = time.monotonic() + timeout
    failed = {"failed", "cancelled", "manual_review"}
    last_status = None
    while True:
        status = result["status"] if result.get("status") in failed else result.get(status_field)
        if progress and status and status != last_status:
            print(f"{label}状态 {status}", file=sys.stderr, flush=True)
            last_status = status
        if status == completed:
            return result
        if status in failed:
            raise CliError(8, failed_code, f"{label}终态为 {status}", details={**identity, "status": status})
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CliError(6, "WAIT_TIMEOUT", f"等待超时，可继续查询{label}状态", retryable=True,
                           details={**identity, "status": status})
        delay = 1
        try:
            result = api.get(path, timeout=min(api.timeout, remaining))
        except CliError as error:
            if not error.retryable:
                error.details = {**identity, "response": error.details}
                raise
            retry_after = error.details.get("retry_after_seconds") if isinstance(error.details, dict) else None
            delay = retry_after if type(retry_after) is int and retry_after > 0 else 1
            if progress:
                print(f"{label}查询将重试，间隔 {delay}s", file=sys.stderr, flush=True)
        if result.get(status_field) != completed and result.get(status_field) not in failed and result.get("status") not in failed:
            time.sleep(max(0, min(delay, deadline - time.monotonic())))


def _read_result(api, identity, *, timeout=None, progress=False, initial=None, managed=False, failed_only=False):
    path = (query(_evaluation_path(identity) + "/results", failed_only="true" if failed_only else None)
            if managed else "/submissions/" + segment(identity))
    if timeout is None:
        return api.get(path)
    field, label, code = ("scoring_status", "托管评分", "EVALUATION_FAILED") if managed else ("status", "评分", "SCORING_FAILED")
    return _wait_for_status(api, path, initial or {}, timeout, {"evaluation_id" if managed else "submission_id": identity},
                            completed="scored", failed_code=code, label=label, progress=progress, status_field=field)


def _read_trace(api, evaluation, task, repeat_index):
    found = None
    for item in _paged_items(api, _evaluation_path(evaluation) + "/trials", task_id=task, repeat_index=repeat_index):
        if item.get("task_id") == task and repeat_index in (None, item.get("repeat_index")):
            reject(found is not None, "指定 --repeat-index 以定位唯一 Trial", code="AMBIGUOUS_TRIAL", exit_code=5)
            found = item
    reject(found is None, "未找到可访问的 Trial", code="TRIAL_NOT_FOUND", exit_code=4)
    return api.get(f"/trials/{segment(_response_id(found, 'trial_id'))}/trace")


def command_leaderboard(args):
    api = cli_api(args)
    reject(args.top and args.top > 200, "--top 最大为 200")
    reject(args.top and args.cursor and args.board, "--top 从榜首读取，请省略 --cursor")
    cost = args.max_total_cost
    currency = args.cost_currency.upper() if args.cost_currency else None
    if ((cost is not None and (not math.isfinite(cost) or cost < 0 or currency is None))
            or (currency is not None and (len(currency) != 3 or not currency.isascii() or not currency.isalpha()))):
        raise CliError(2, "INVALID_ARGUMENT", "费用筛选需要有效的三字母币种和非负上限")
    reject(args.max_p95_ms is not None and args.max_p95_ms < 0, "延迟上限必须为非负整数")

    def entries(board, cursor=None):
        return api.get(query(f"/leaderboards/{segment(board)}/entries", limit=args.top or args.limit, cursor=cursor,
                             verified_only="true" if args.verified_only else None, max_p95_ms=args.max_p95_ms,
                             cost_currency=currency, max_total_cost=cost))

    if args.board:
        reject(args.dataset or args.profile, "--board 已定位榜单组")
        return entries(args.board, args.cursor)
    reject((args.verified_only and not args.top) or args.max_p95_ms is not None or currency, "筛选条目需要先用 --board 指定榜单组")
    reject(not args.dataset or not args.profile, "请用 --dataset 与 --profile 发现榜单组")
    groups = api.get(query("/leaderboards", dataset=_dataset(api, args.dataset), profile=args.profile,
                           limit=args.limit, cursor=args.cursor))
    if not args.top:
        return groups
    items = _items(groups)
    if not items:
        return {"items": [], "next_cursor": None}
    if len(items) == 1 and not (groups.get("next_cursor") or args.cursor):
        return entries(items[0].get("board_id"))
    ranked = [{**group, "entries": _items(entries(group.get("board_id")))} for group in items]
    return {**groups, "items": ranked, "top_per_group": args.top}


def command_bundle(args):
    if args.trace_template is not None:
        reject(args.results or args.plan or args.out_dir or args.traces, "--trace-template FILE 单独使用")
        if __package__.startswith('src.'):
            from src.kb_core.trace_protocol import trace_template
        else:
            from kb_core.trace_protocol import trace_template
        _write_jsonl(args.trace_template, trace_template(), "Trace 模板文件已存在")
        return {"trace_template": str(args.trace_template), "schema_version": "kb-client-trace/1"}
    reject(not (args.results and args.plan and args.out_dir),
           "用 bundle RESULTS --plan PLAN_FILE --out-dir DIR 生成证据目录")
    return prepare_bundle(Path(args.results), args.plan, args.out_dir, trace_path=args.traces,
                          secrets=trace_secrets(args.token))


def _submit(api, args):
    created = upload_bundle(api, args.bundle, key=args.idempotency_key)
    submission = _response_id(created, "submission_id")
    initial = created if created.get("summary") or created.get("status") != "scored" else {}
    return {**created, **_read_result(api, submission, timeout=args.timeout or 180, initial=initial,
                                         progress=args.progress)}


def command_submission(args):
    api = cli_api(args)
    identity = args.submission_id
    managed = identity.startswith("eval_")
    reject(args.show_answers and args.section != "score", "--show-answers 用于 --section score")
    reject((args.task or args.repeat_index) and args.section != "trace", "--task 和 --repeat-index 用于 --section trace")
    if args.section == "trace":
        reject(not args.task or args.wait or args.format == "md" or args.failed_only, "用 submission ID --section trace --task TASK 查询轨迹")
        evaluation = identity if managed else _read_result(api, identity).get("evaluation_id")
        reject(not evaluation, "该提交没有托管轨迹引用，可在管理员面板查看已导出的 MLflow 轨迹", code="TRACE_UNAVAILABLE", exit_code=4)
        return _read_trace(api, evaluation, args.task, args.repeat_index)
    reject(args.failed_only and not managed, "--failed-only 需要使用托管 Evaluation ID")
    timeout = args.timeout if args.wait else None
    result = _read_result(api, identity, timeout=timeout, managed=managed, failed_only=args.failed_only)
    if args.section == "score":
        submission_id = result.get("submission_id") or (identity if not managed else None)
        assessment_id = result.get("assessment_set_id")
        reject(args.show_answers and not (submission_id and assessment_id),
               "评分完成后才可查询错题答案", code="ASSESSMENT_NOT_READY", exit_code=5)
        if submission_id and assessment_id:
            scores = api.get(query(f"/submissions/{segment(submission_id)}/assessments",
                                   assessment_set_id=assessment_id, failed_only="true",
                                   show_answers="true" if args.show_answers else None))
            if args.show_answers and scores.get("answers_included") is not True:
                raise CliError(7, "ANSWER_REPORT_UNAVAILABLE", "当前服务未提供授权错题答案，请使用更新后的服务")
            result["wrong_tasks"] = [item for item in _items(scores) if item.get("pass") is False]
    if args.format == "md":
        return _submission_report(args, result)
    if args.section == "all":
        return result
    fields = {
        "status": ("status", "scoring_status", "expected_tasks", "expected_trials"),
        "score": ("status", "scoring_status", "summary", "assessment_set_id", "resources", "failed_trials",
                  "wrong_tasks", "score_source"),
        "review": ("review_status", "reviewed_set_id", "review_revision", "assessment_set_id"),
    }
    return _fields(result, ("submission_id", "evaluation_id", "plan_id", "content_digest",
                            *PLAN_CONTEXT_FIELDS, *fields[args.section]))


def _submission_report(args, result):
    data = _fields(result, ("plan_id", "status", "review_status", "assessment_set_id", "reviewed_set_id",
                            "score_source", "dataset", "dataset_digest", "profile", "agent_config_id", "wrong_tasks"))
    identity = result.get("submission_id") or result.get("evaluation_id") or args.submission_id
    id_field = "evaluation_id" if str(identity).startswith("eval_") else "submission_id"
    data[id_field] = identity
    summary = result.get("summary") or {}
    coverage = summary.get("coverage") or {}
    data["score"] = {key: summary.get(key) for key in ("overall", "passed", "total")}
    data["coverage"] = {key: coverage.get(key) for key in ("submitted", "expected", "rate")}

    def value(item):
        return "—" if item is None else str(item).replace("\r", " ").replace("\n", " ").replace("`", "\\`")

    lines = [
        "# KB-Bench 提交报告", "",
        f"- {'执行' if id_field == 'evaluation_id' else '提交'} ID `{value(identity)}`",
        f"- 计划 ID `{value(data.get('plan_id'))}`",
        f"- 评分状态 `{value(result.get('scoring_status') or data.get('status'))}`",
        f"- 审核状态 `{value(data.get('review_status'))}`",
        f"- 分数 {value(summary.get('overall'))}（通过 {value(summary.get('passed'))}/{value(summary.get('total'))}）",
        f"- 覆盖率 {value(coverage.get('submitted'))}/{value(coverage.get('expected'))}",
        f"- 评分版本 `{value(data.get('assessment_set_id'))}`",
    ]
    if data.get("wrong_tasks"):
        lines += ["", "## 未通过的题目", ""]
        for item in data["wrong_tasks"]:
            lines.append(f"- `{value(item['task_id'])}` · 第 {item['repeat_index']} 轮 · {value(item['reason_code'])}")
            for field, label in (("question", "题目"), ("model_answer", "模型作答"), ("standard_answer", "标准答案")):
                if field in item:
                    lines.append(f"  - {label} {value(item[field])}")
    markdown = "\n".join(lines) + "\n"
    return {**data, "markdown": markdown} if args.json else markdown


def command_doctor(args):
    api = cli_api(args)
    diagnostics = {"api": api.base, "token_configured": bool(api.token), "token_source": args.token_source,
                   "reachable": False, "evaluation_api": False, "token_valid": None,
                   "execution_mode": "external",
                   "frozen_datasets": [], "recommended_profile": None}
    failure_field = "check_error"
    try:
        diagnostics["reachable"] = api.request("/healthz").get("ok") is True
        diagnostics["evaluation_api"] = api.evaluation_prefix + "/datasets" in api.request("/openapi.json").get("paths", {})
        if api.token and diagnostics["evaluation_api"]:
            failure_field = "auth_check_error"
            api.get("/datasets?limit=1")
            diagnostics["token_valid"] = True
            failure_field = "dataset_check_error"
            page = api.get("/datasets?status=frozen&limit=5")
            fields = ("dataset_id", "track", "version", "dataset_digest")
            diagnostics.update(frozen_datasets=[_fields(item, fields) for item in _items(page)],
                               frozen_datasets_truncated=bool(page.get("next_cursor")))
    except CliError as error:
        diagnostics[failure_field] = error.code
        if failure_field == "auth_check_error" and error.code in {"INVALID_TOKEN", "AUTH_REQUIRED", "HTTP_401"}:
            diagnostics["token_valid"] = False
    if args.profile:
        check = {"profile": args.profile, "execution_mode": "external", "ready": False}
        try:
            reject(diagnostics["token_valid"] is not True,
                   "需要有效令牌", code=diagnostics.get("auth_check_error", "AUTH_REQUIRED"))
            plan = _create_plan(api, args, dry_run=True)
            check.update(_fields(plan, PLAN_CONTEXT_FIELDS), **(plan.get("admission") or {"ready": True}))
        except (CliError, FileNotFoundError) as error:
            check["error_code"] = error.code if isinstance(error, CliError) else "CONFIG_REQUIRED"
        diagnostics["profile_check"] = check
    return diagnostics
