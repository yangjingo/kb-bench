"""KB-Bench commands for evaluation, evidence and results."""

import argparse
import json
import math
import os
import sys
import time

import yaml
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from importlib.metadata import entry_points
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from .artifacts import (
    BUNDLE_CONTEXT_FIELDS, download_dataset, prepare_bundle, trace_secrets, upload_bundle, validate_bundle,
    write_bundle_manifest,
)
from .dataset import collect_info, validate_results
from .evalsets import _ver_key
from .runner_bundle import show_progress, trace_redaction_secrets
from .transport import Api, CliError, json_bytes, query, segment

from harness import pi

PROFILES = ("smoke", "capability", "regression", "full", "certified")
DEFAULT_API = "http://127.0.0.1:8000"
PLAN_CONTEXT_FIELDS = ("dataset", "dataset_digest", "profile", "agent_config_id", "expected_trials",
                       "repeat_count", "repeat_seeds")
MIGRATIONS = {
    "info": "list --detail DATASET", "plan": "eval（外部运行用 eval --plan-file FILE）",
    "run": "eval --execute", "validate": "eval --bundle DIR", "submit": "eval --bundle DIR --execute",
    "status": "submission ID --section status", "results": "submission ID --section score",
    "trace": "submission ID --section trace --task TASK", "report": "submission ID --format md",
    "compare": "--experimental compare", "admin": "--experimental admin", "request": "--experimental request",
}
EXPERIMENTAL = {"compare", "admin", "request"}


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
    parser.add_argument("--experimental", action="store_true", default=argparse.SUPPRESS,
                        help=help_for("显示实验性命令，用法 --experimental --help"))


def paging(parser):
    parser.add_argument("--limit", type=positive_int, default=50, help="单页最大条数")
    parser.add_argument("--cursor", help="服务端返回的分页游标")


def config_flags(parser, *, default=None):
    parser.add_argument("-c", "--config", type=Path, default=default, help="AgentConfig YAML 或 JSON 文件")
    parser.add_argument("-d", "--dataset", default="", help="数据集及版本 track@version")
    parser.add_argument("--profile", choices=PROFILES, help="评测 Profile")


def plan_flags(parser):
    config_flags(parser)
    parser.add_argument("--baseline", help="托管 regression 的比较基线")
    parser.add_argument("--filter", default="", help="capability 题目过滤条件")
    parser.add_argument("--tasks", action="store_true", help="预览时显示题面")
    parser.add_argument("--idempotency-key", help=argparse.SUPPRESS)


def legacy_plan_flags(parser, *, run=False):
    plan_flags(parser)
    modes = parser.add_mutually_exclusive_group()
    for flag, value in (("--local", "local"), ("--remote", "managed")):
        modes.add_argument(flag, dest="execution_mode", action="store_const", const=value)
    parser.add_argument("--dry-run", action="store_true", help="请求无副作用的计划预览")
    if run:
        parser.add_argument("--plan", help="已冻结的计划 ID")
        wait_flags(parser)
    else:
        modes.add_argument("--external", dest="execution_mode", action="store_const", const="external")


def wait_flags(parser, *, wait_help=None, timeout_help=None):
    parser.add_argument("--wait", action="store_true", help=wait_help)
    parser.add_argument("--timeout", type=positive_int, default=180, help=timeout_help)


def trace_flags(parser, *, required=False):
    parser.add_argument("--task", required=required, help="查看轨迹时指定题目 ID")
    parser.add_argument("--repeat-index", type=positive_int, help="定位该题的轮次")


def progress_flags(parser):
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--progress", dest="progress", action="store_true", help="在 stderr 显示 Trial 进度和等待重试提示")
    mode.add_argument("--quiet", dest="progress", action="store_false", help="隐藏运行进度，保留错误输出")
    parser.set_defaults(progress=None)


def add_command(commands, name, action=None, *, help=None):
    parser = commands.add_parser(name, help=help) if help else commands.add_parser(name)
    common(parser)
    parser.set_defaults(action=action)
    return parser


def register(commands):
    doctor = add_command(commands, "doctor", command_doctor, help="检查服务、令牌、Pi 与网关配置")
    doctor.add_argument("--harness", choices=("pi",), default="pi", help=argparse.SUPPRESS)
    config_flags(doctor, default=Path("agent.yaml"))
    doctor.set_defaults(filter="", baseline=None, tasks=False, idempotency_key=None)
    doctor.add_argument("--remote", action="store_true", help="校验托管执行条件")
    listing = add_command(commands, "list", command_list, help="列出冻结数据集及其可用 Profile")
    paging(listing)
    listing.add_argument("--detail", metavar="DATASET", help="查看单个数据集的详情")
    download = add_command(commands, "download", command_download, help="下载并校验冻结快照")
    download.add_argument("-d", "--dataset", default="")
    download.add_argument("--dir", dest="target_dir")
    download.add_argument("--dry-run", action="store_true")
    evaluate = add_command(commands, "eval", command_eval, help="预览评测，或执行、上传并等待评分")
    plan_flags(evaluate)
    evaluate.add_argument("--repeat", type=positive_int, help="同题重复运行次数，默认使用冻结配置")
    evaluate.add_argument("--seed", type=int, help="支持种子的运行器使用的起始种子")
    evaluate.add_argument("--execute", action="store_true", help="执行并等待评分。省略时只做预览或本地校验")
    mode = evaluate.add_mutually_exclusive_group()
    mode.add_argument("--remote", action="store_true", help="使用托管运行器")
    mode.add_argument("--bundle", type=Path, help="校验已有证据目录，搭配 --execute 提交")
    mode.add_argument("--plan-file", type=Path, help="冻结外部作答计划并保存到该文件")
    evaluate.add_argument("--out-dir", type=Path, help="本地执行的证据目录")
    evaluate.add_argument("--timeout", type=positive_int, help="执行后的等待秒数，默认 180")
    progress_flags(evaluate)
    bundle = add_command(commands, "bundle", command_bundle, help="将外部作答打包为证据目录")
    bundle.add_argument("results", nargs="?", help="逐题 results.jsonl，或产物计划对应的 reconciliation.json")
    bundle.add_argument("bundle_dir", nargs="?", type=Path, help=argparse.SUPPRESS)
    bundle.add_argument("--plan", type=Path, help="eval --plan-file 生成的计划文件")
    bundle.add_argument("--out-dir", type=Path, help="新的证据目录")
    bundle.add_argument("--trace-template", type=Path, metavar="FILE", help="写出 Trace JSONL 模板")
    bundle.add_argument("--traces", type=Path, metavar="FILE", help="将本地记录的 Trace JSONL 转换并加入证据束")
    submission = add_command(commands, "submission", command_submission, help="查看状态、评分、审核或授权轨迹")
    submission.add_argument("submission_id", metavar="ID", help="提交 ID 或托管执行的 Evaluation ID")
    submission.add_argument("--section", choices=("all", "status", "score", "trace", "review"), default="all")
    trace_flags(submission)
    submission.add_argument("--format", choices=("json", "md"), default="json")
    wait_flags(submission, wait_help="等待评分完成", timeout_help="等待评分的秒数")
    submission.add_argument("--failed-only", action="store_true", help="托管评分附带失败题明细")
    submission.add_argument("--show-answers", action="store_true", help="授权后查看错题作答和标准答案")
    leaderboard = add_command(commands, "leaderboard", command_leaderboard, help="查询榜单，按评测条件取前 N 名")
    leaderboard.add_argument("--dataset")
    leaderboard.add_argument("--profile", choices=PROFILES)
    leaderboard.add_argument("--board", help="多个条件分组时指定要查看的榜单组")
    leaderboard.add_argument("--top", type=positive_int, help="返回榜单前 N 名")
    leaderboard.add_argument("--verified-only", action="store_true", help="仅显示审核通过的条目")
    leaderboard.add_argument("--max-p95-ms", type=int, help=argparse.SUPPRESS)
    leaderboard.add_argument("--cost-currency", help=argparse.SUPPRESS)
    leaderboard.add_argument("--max-total-cost", type=float, help=argparse.SUPPRESS)
    paging(leaderboard)
    init = add_command(commands, "init-agent", command_init_agent, help="探测 Pi 版本并生成 AgentConfig")
    init.add_argument("--harness", choices=("pi",), default="pi")
    init.add_argument("--model", help="必填，显式指定被评测模型的精确 ID")
    init.add_argument("--model-name", help="榜单显示名，默认使用模型 ID")
    init.add_argument("--provider", help="模型供应商；模型 ID 无供应商前缀时必填")
    init.add_argument("--gateway-url", help="确认并固定本次评测的 OpenAI 兼容 API 根地址")
    init.add_argument("--out", type=Path, default=Path("agent.yaml"), help="输出文件，默认 agent.yaml")


def register_migrations(commands, name):
    actions = {
        "info": command_list, "plan": command_run, "run": command_run, "validate": command_validate,
        "submit": command_submit,
    }
    parser = add_command(commands, name, actions.get(name, command_legacy_query))
    if name in {"info", "validate"}:
        parser.add_argument("-d", "--dataset", dest="detail" if name == "info" else "dataset", default="")
    if name == "info":
        parser.set_defaults(limit=50, cursor=None)
    if name in {"plan", "run"}:
        legacy_plan_flags(parser, run=name == "run")
    if name in {"status", "results", "trace"}:
        parser.add_argument("evaluation")
    if name in {"submit", "validate"}:
        parser.add_argument("results", metavar="BUNDLE" if name == "submit" else None)
        parser.add_argument("--plan", required=name == "submit")
    if name in {"submit", "run"}:
        progress_flags(parser)
    if name == "run":
        parser.add_argument("--out-dir", type=Path, help="本地 runner 的证据束输出目录")
        parser.add_argument("--submit", action="store_true", help="本地校验后上传并提交评分")
    elif name == "validate":
        parser.add_argument("--server", action="store_true")
        parser.add_argument("--report", action="store_true", help="输出证据执行摘要")
    elif name == "submit":
        parser.add_argument("--idempotency-key")
        parser.add_argument("--dry-run", action="store_true")
        wait_flags(parser)
    elif name == "report":
        parser.add_argument("--submission", required=True, dest="submission_id")
        parser.add_argument("--format", choices=("md", "json"), default="md")
    elif name == "status":
        wait_flags(parser)
    elif name == "results":
        parser.add_argument("--failed-only", action="store_true")
    elif name == "trace":
        trace_flags(parser, required=True)


def register_experimental(commands):
    compare = add_command(commands, "compare", command_compare, help="对比两次评测")
    compare.add_argument("base", metavar="BASE_OR_CANDIDATE")
    compare.add_argument("candidate", nargs="?")
    compare.add_argument("--fail-on-regression", action="store_true", help="显式检查回归门禁，未通过时返回退出码 9")
    compare.add_argument("--limit", type=positive_int, help="逐题变化的单页条数")
    compare.add_argument("--cursor", help="逐题变化的分页游标")
    admin = add_command(commands, "admin", help="查看待审提交与审核评分")
    admin_commands = admin.add_subparsers(dest="admin_command", required=True)
    admin_list = add_command(admin_commands, "list", command_admin_list, help="按状态列出提交")
    paging(admin_list)
    admin_list.add_argument("--status", default="pending", choices=("pending", "verified", "rejected", "all"))
    review = add_command(admin_commands, "review", command_review, help="按提交 ID 审核评分")
    review.add_argument("submission_id")
    review.add_argument("decision", choices=("verify", "reject"))
    review.add_argument("--reason", required=True)
    review.add_argument("--assessment-set-id")
    review.add_argument("--review-revision", type=int)
    review.add_argument("--idempotency-key")
    review.add_argument("--dry-run", action="store_true")
    add_command(commands, "request", command_request, help="读取评测 API").add_argument("path", help="资源 GET 路径，如 /datasets")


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
        if "@" in reference:
            return reference
    if reference:
        return _latest_dataset(api, reference)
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
    if args.detail or args.command == "info":
        if args.detail and Path(args.detail).is_file():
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
    reject(path is None, "请通过 -c 指定 AgentConfig", code="CONFIG_REQUIRED")
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        json_bytes(config)
    except (yaml.YAMLError, TypeError, ValueError, RecursionError):
        raise CliError(2, "INVALID_AGENT_CONFIG", "AgentConfig 应为可序列化的 YAML 或 JSON 对象") from None
    if (not isinstance(config, dict) or config.get("schema_version") != "agent_config/v2"
            or any(not isinstance(config.get(name), dict) for name in ("model", "harness"))):
        raise CliError(2, "INVALID_AGENT_CONFIG", "需要 agent_config/v2 及 model、harness 对象")
    _reject_credentials(config)
    return config


def _gateway_status(expected_endpoint=None):

    settings = {field: os.environ.get(name, "").strip() for field, name in
                (("base_url", "VERIFY_LM_BASE_URL"), ("api_key", "VERIFY_LM_API_KEY"))}
    gateway = {field + "_configured": bool(value and not value.startswith("<")) for field, value in settings.items()}
    gateway.update(protocol=pi.PI_GATEWAY_PROTOCOL, verification="configuration_only")
    actual = None
    if gateway["base_url_configured"]:
        try:
            url, gateway["host"] = pi.gateway_endpoint(settings["base_url"])
            actual = pi.endpoint_digest(url)
        except CliError as error:
            gateway["error_code"] = error.code
    if expected_endpoint is not None:
        gateway["endpoint_matches_config"] = actual == expected_endpoint
    return gateway


def _local_pi_target(config):
    return {"model_id": config["model"].get("snapshot"), "provider": config["model"].get("provider"),
            "adapter": config["harness"].get("adapter"),
            "gateway": _gateway_status(config["harness"].get("pi_gateway_digest"))}


def command_init_agent(args):

    model = (args.model or "").strip()
    reject(not model, "缺少精确模型 ID", code="MODEL_ID_REQUIRED")
    provider = (args.provider or (model.split("/", 1)[0] if "/" in model else "")).strip()
    reject(not provider, "模型 ID 无供应商前缀时请用 --provider 指定模型供应商", code="MODEL_PROVIDER_REQUIRED")
    gateway = pi.gateway_endpoint(args.gateway_url) if args.gateway_url else None
    config = {
        "schema_version": "agent_config/v2",
        "model": {"name": (args.model_name or "").strip() or model, "provider": provider, "snapshot": model},
        "harness": {"name": "Pi", "revision": pi.pi_version(), "adapter": "pi-local"},
    }
    if gateway:
        config["harness"]["pi_gateway_digest"] = pi.endpoint_digest(gateway[0])
    try:
        with args.out.open("x", encoding="utf-8") as output:
            yaml.safe_dump(config, output, allow_unicode=True, sort_keys=False)
    except FileExistsError:
        raise CliError(5, "DESTINATION_EXISTS", "AgentConfig 已存在，请为 --out 指定一个新文件",
                       details={"path": str(args.out)}) from None
    target = _local_pi_target(config)
    if gateway:
        target["gateway"]["confirmed_host"] = gateway[1]
    return {"config": str(args.out), "model": config["model"], "harness": config["harness"], "evaluation_target": target}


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


def _plan_body(api, args, mode, config=None):
    profile = args.profile or "smoke"
    reject(profile == "certified" and (mode != "managed" or args.filter),
           "certified 需要 --remote，且不能使用自选过滤条件", code="INVALID_CERTIFIED_PLAN")
    reject(args.baseline and (profile != "regression" or mode != "managed"),
           "--baseline 需要 --profile regression --remote", code="INVALID_REGRESSION_BASELINE")
    config = _agent_config(args.config) if config is None else config
    body = {"dataset": _dataset(api, args.dataset), "profile": profile, "execution_mode": mode,
            "agent_config": config, "filters": _filters(args.filter)}
    body.update({field: value for field, value in (
        ("baseline_evaluation_id", args.baseline or None), ("repeat_count", getattr(args, "repeat", None)),
        ("seed", getattr(args, "seed", None)),
    ) if value is not None})
    return body


def _create_plan(api, args, mode, dry_run, config=None):
    body = _plan_body(api, args, mode, config)
    key = f"{args.idempotency_key}:plan" if args.idempotency_key and not dry_run else None
    result = api.post("/evaluations/plan", {**body, **({"dry_run": True} if dry_run else {})}, key=key)
    if "repeat_count" in body and result.get("repeat_count") != body["repeat_count"]:
        raise CliError(7, "REPEAT_NOT_CONFIRMED", "服务未确认指定的重复次数，请检查服务是否已更新")
    if "seed" in body:
        count = result.get("repeat_count")
        if (type(count) is not int or not 1 <= count <= 20
                or result.get("repeat_seeds") != list(range(body["seed"], body["seed"] + count))):
            raise CliError(7, "REPEAT_SEEDS_NOT_CONFIRMED", "服务未确认指定的种子序列")
    if dry_run:
        result.pop("plan_id", None)
        if not args.tasks:
            result.pop("tasks", None)
        if mode == "local" and body["agent_config"]["harness"].get("adapter") == "pi-local":
            result["evaluation_target"] = _local_pi_target(body["agent_config"])
    return {"dataset": body["dataset"], "profile": body["profile"], **result}


def command_eval(args):
    reject(args.repeat is not None and args.repeat > 20, "--repeat 最大为 20")
    reject(args.seed is not None and not 0 <= args.seed <= 2**31 - 20, "--seed 超出支持范围")
    reject(args.timeout is not None and not args.execute, "--timeout 用于执行后的等待")
    reject(args.tasks and (args.execute or args.bundle or args.plan_file), "--tasks 用于计划预览")
    args.timeout = args.timeout or 180
    args.wait = args.execute
    if args.bundle:
        configured = args.config or args.dataset or args.profile or args.filter or args.baseline or args.out_dir
        reject(configured or args.repeat is not None or args.seed is not None,
                        "证据束已绑定评测配置，请只指定 --bundle 及是否执行提交")
        data = {"bundle": str(args.bundle), **_local_validation(args.bundle)}
        if args.execute:
            data.update(_submit(cli_api(args), args.bundle, data["plan_id"], args))
        return data

    args.config = args.config or Path("agent.yaml")
    mode = "managed" if args.remote else "local"
    reject(args.out_dir and (not args.execute or args.remote), "--out-dir 用于实际本地执行")
    if args.plan_file:
        reject(args.execute, "--plan-file 只冻结外部作答计划")
        reject(os.path.lexists(args.plan_file), "外部计划文件已存在", code="DESTINATION_EXISTS", exit_code=5)
        reject(not args.plan_file.parent.is_dir(), "外部计划文件的父目录不存在", code="FILE_NOT_FOUND", exit_code=4)
        plan = _create_plan(cli_api(args), args, "external", dry_run=False)
        _write_jsonl(args.plan_file, plan, "外部计划文件已存在")
        return {**_fields(plan, PLAN_CONTEXT_FIELDS), "plan_id": plan.get("plan_id"), "plan_file": str(args.plan_file)}
    return _execute_plan(cli_api(args), args, mode, dry_run=not args.execute, submit=True, wait_for_score=True)


def _write_jsonl(path, value, exists_message):
    try:
        with path.open("xb") as target:
            target.write(json_bytes(value) + b"\n")
    except FileExistsError:
        raise CliError(5, "DESTINATION_EXISTS", exists_message) from None


def _fields(data, names):
    return {field: data[field] for field in names if field in data}


def command_run(args):
    if args.command == "plan":
        return _create_plan(cli_api(args), args, args.execution_mode or "local", args.dry_run)
    reject(args.plan and (args.config or args.dataset or args.profile or args.filter or args.baseline), "--plan 已绑定配置、数据集、Profile 和基线")
    reject(args.plan and args.dry_run, "已有计划无需预览，请使用 plan --dry-run 查看新计划")
    reject(args.wait and args.dry_run, "--wait 与 --dry-run 不能同时使用")
    reject(args.submit and (args.execution_mode == "managed" or args.dry_run), "--submit 用于实际本地执行")
    reject(not (args.plan or args.config), "请提供 --plan 或 -c AgentConfig", code="CONFIG_REQUIRED")
    mode = args.execution_mode or "local"
    if not args.dry_run:
        reject(mode != "local" and args.out_dir, "--out-dir 用于本地执行")
        reject(mode == "local" and args.wait and not args.submit, "本地执行的 --wait 需要 --submit")
    return _execute_plan(cli_api(args), args, mode, dry_run=args.dry_run, submit=args.submit, plan_id=args.plan)


def _execute_plan(api, args, mode, *, dry_run, submit, plan_id=None, wait_for_score=False):
    if dry_run:
        return _create_plan(api, args, mode, dry_run=True)
    if mode == "local":
        reject(plan_id, "本地运行需要 -c AgentConfig 和公开 Profile", code="INVALID_LOCAL_RUN")
        return _run_local(api, args, submit=submit)
    plan = {"plan_id": plan_id} if plan_id else _create_plan(api, args, "managed", dry_run=False)
    created = api.post("/evaluations", {"plan_id": _response_id(plan, "plan_id")}, key=args.idempotency_key)
    result = {**_fields(plan, PLAN_CONTEXT_FIELDS), **created}
    if args.wait:
        evaluation = _response_id(created, "evaluation_id")
        final = (_read_result(api, evaluation, timeout=args.timeout, progress=args.progress is True, managed=True)
                 if wait_for_score else _wait(api, evaluation, created, args.timeout, progress=args.progress is True))
        result.update(final)
    return result


def _run_local(api, args, *, submit):
    reject(args.profile == "certified", "本地运行需要 -c AgentConfig 和公开 Profile", code="INVALID_LOCAL_RUN")
    config = _agent_config(args.config)
    adapter = config["harness"].get("adapter")
    reject(not _has_text(adapter), "本地执行需要配置 harness.adapter", code="ADAPTER_REQUIRED")
    if adapter == "pi-local" and _local_pi_target(config)["gateway"].get("endpoint_matches_config") is False:
        raise CliError(5, "MODEL_GATEWAY_MISMATCH", "运行环境的网关与 AgentConfig 中确认的地址不一致")
    registered = list(entry_points(group="kb_bench.runners", name=adapter))
    if len(registered) != 1:
        raise CliError(5, "LOCAL_RUNNER_UNAVAILABLE", "请安装与 harness.adapter 匹配的本地 runner",
                       details={"adapter": adapter})
    try:
        runner = registered[0].load()
    except ImportError:
        raise CliError(5, "LOCAL_RUNNER_UNAVAILABLE", "本地 runner 无法导入",
                       details={"adapter": adapter}) from None
    reject(not callable(runner), "runner 入口必须可调用", code="INVALID_LOCAL_RUNNER", exit_code=5)
    exists_message = "证据束输出目录已存在"
    reject(args.out_dir and os.path.lexists(args.out_dir), exists_message, code="DESTINATION_EXISTS", exit_code=5)
    plan = _create_plan(api, args, "local", dry_run=False, config=config)
    plan_id, digest = plan.get("plan_id"), plan.get("dataset_digest")
    reject(not (_has_text(plan_id) and isinstance(digest, str)),
           "本地运行需要服务返回 plan_id 和 dataset_digest", code="INVALID_RESPONSE", exit_code=7)
    destination = args.out_dir or Path("outputs") / segment(plan_id)
    reject(os.path.lexists(destination), exists_message,
           code="DESTINATION_EXISTS", exit_code=5, details={"plan_id": plan_id})
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as directory:
        bundle = Path(directory) / "bundle"
        bundle.mkdir()
        progress_token = show_progress.set(args.progress is not False)
        redaction_token = trace_redaction_secrets.set(trace_secrets(args.token))
        started = time.monotonic()
        try:
            output = open(os.devnull, "w") if args.progress is False else nullcontext(sys.stderr)
            with output as diagnostics, redirect_stdout(diagnostics), redirect_stderr(diagnostics):
                runner(plan, bundle)
        except CliError:
            raise
        except Exception as error:
            details = {"plan_id": plan_id}
            if getattr(error, "winerror", None) == 4551:
                raise CliError(5, "WINDOWS_EXECUTION_BLOCKED", "Windows 策略拦截了本地 runner", details=details) from None
            details["error_type"] = type(error).__name__
            raise CliError(8, "LOCAL_RUN_FAILED", "本地 runner 执行失败", details=details) from None
        finally:
            trace_redaction_secrets.reset(redaction_token)
            show_progress.reset(progress_token)
        duration_ms = round((time.monotonic() - started) * 1000)
        _, manifest, report = validate_bundle(bundle, plan_id)
        reject(report["dataset_digest"] != digest, "证据束与冻结数据集摘要不符", code="DATASET_DIGEST_MISMATCH", exit_code=5)
        expected = plan.get("expected_trials")
        reject(type(expected) is int and expected != report["trials"],
               "本地证据束的 Trial 总数与计划不符", code="TRIAL_COUNT_MISMATCH", exit_code=5)
        if any(manifest.get(field) != plan.get(field) for field in BUNDLE_CONTEXT_FIELDS):
            write_bundle_manifest(bundle, plan_id, digest, [item["path"] for item in manifest["files"]], plan=plan)
            _, _, report = validate_bundle(bundle, plan_id)
        bundle.rename(destination)
    result = {**report, **_fields(plan, PLAN_CONTEXT_FIELDS), "bundle": str(destination), "duration_ms": duration_ms}
    if not submit:
        return result
    try:
        return {**result, **_submit(api, destination, plan_id, args)}
    except CliError as error:
        details = error.details if isinstance(error.details, dict) else {"response": error.details}
        error.details = {"plan_id": plan_id, "bundle": str(destination),
                         **(details if error.details is not None else {})}
        raise


def _wait(api, evaluation, result, timeout, *, progress=False):
    return _wait_for_status(api, _evaluation_path(evaluation), result, timeout, {"evaluation_id": evaluation},
                            completed="completed", failed_code="EVALUATION_FAILED", label="评测", progress=progress)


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


def command_legacy_query(args):
    api = cli_api(args)
    if args.command == "report":
        return _submission_report(args, _read_result(api, args.submission_id))
    if args.command == "results":
        return _read_result(api, args.evaluation, managed=True, failed_only=args.failed_only)
    if args.command == "trace":
        return _read_trace(api, args.evaluation, args.task, args.repeat_index)
    return (_wait(api, args.evaluation, {}, args.timeout) if args.wait
            else api.get(_evaluation_path(args.evaluation)))


def _read_trace(api, evaluation, task, repeat_index):
    found = None
    for item in _paged_items(api, _evaluation_path(evaluation) + "/trials", task_id=task, repeat_index=repeat_index):
        if item.get("task_id") == task and repeat_index in (None, item.get("repeat_index")):
            reject(found is not None, "指定 --repeat-index 以定位唯一 Trial", code="AMBIGUOUS_TRIAL", exit_code=5)
            found = item
    reject(found is None, "未找到可访问的 Trial", code="TRIAL_NOT_FOUND", exit_code=4)
    return api.get(f"/trials/{segment(_response_id(found, 'trial_id'))}/trace")


def command_compare(args):
    base, candidate = (args.base, args.candidate) if args.candidate else (None, args.base)
    result = cli_api(args).get(query("/evaluations/compare", base=base, candidate=candidate,
                                     cursor=args.cursor, limit=args.limit))
    gate = result.get("regression_gate")
    if args.fail_on_regression:
        if gate is None:
            delta = result.get("paired_delta")
            reject(type(delta) not in (float, int) or result.get("comparable") is False,
                   "没有可用于门禁的配对差值", code="INCOMPARABLE_EVALUATIONS", exit_code=5)
            gate = {"status": "failed" if delta < 0 else "passed"}
        if gate.get("status") == "failed":
            raise CliError(9, "REGRESSION_GATE_FAILED",
                           "配对分数低于冻结门禁阈值" if result.get("regression_gate") is not None else "配对分数下降", details=result)
        if gate.get("status") != "passed":
            raise CliError(5, gate.get("reason_code") or "REGRESSION_GATE_UNAVAILABLE",
                           "无法按冻结条件判定回归门禁", details=result)
    return result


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


def command_validate(args):
    reject(args.report and (args.server or args.dataset), "--report 查看本地证据束")
    reject(args.server and not args.plan, "--server 需要 --plan", code="PLAN_REQUIRED")
    if args.report or args.plan:
        reject(args.dataset, "证据束的评测集由 --plan 确定")
        bundle = Path(args.results)
        return (upload_bundle(cli_api(args), bundle, args.plan, validation_only=True)
                if args.server else _local_validation(bundle, args.plan))
    report = validate_results(args.results, spec=args.dataset)
    reject(not report["valid"], "指标校验失败", code="INVALID_METRICS", details=report)
    return report


def command_bundle(args):
    if args.trace_template is not None:
        reject(args.results or args.bundle_dir or args.plan or args.out_dir or args.traces, "--trace-template FILE 单独使用")
        if __package__.startswith('src.'):
            from src.kb_core.trace_protocol import trace_template
        else:
            from kb_core.trace_protocol import trace_template
        _write_jsonl(args.trace_template, trace_template(), "Trace 模板文件已存在")
        return {"trace_template": str(args.trace_template), "schema_version": "kb-client-trace/1"}
    if args.results == "report" and args.bundle_dir is not None:
        print("kb-bench bundle report 已并入 eval --bundle DIR。旧入口仅保留一个发布周期。", file=sys.stderr)
        reject(args.plan or args.out_dir or args.traces, "用 bundle report BUNDLE 直接检查已有证据目录")
        return {"bundle": str(args.bundle_dir), **validate_bundle(args.bundle_dir)[2]}
    reject(args.bundle_dir is not None or not (args.results and args.plan and args.out_dir),
           "用 bundle RESULTS --plan PLAN_FILE --out-dir DIR 生成证据目录")
    return prepare_bundle(Path(args.results), args.plan, args.out_dir, trace_path=args.traces,
                          secrets=trace_secrets(args.token))


def _local_validation(path, plan_id=None):
    return {"valid": True, **validate_bundle(path, plan_id)[2]}


def command_submit(args):
    if args.dry_run:
        reject(args.wait, "--dry-run 与 --wait 不能同时使用")
        return {**_local_validation(Path(args.results), args.plan), "dry_run": True}
    return _submit(cli_api(args), Path(args.results), args.plan, args)


def _submit(api, bundle, plan_id, args):
    created = upload_bundle(api, bundle, plan_id, validation_only=False, key=args.idempotency_key)
    if not args.wait:
        return created
    submission = _response_id(created, "submission_id")
    initial = created if created.get("summary") or created.get("status") != "scored" else {}
    return {**created, **_read_result(api, submission, timeout=args.timeout, initial=initial,
                                         progress=args.progress is True)}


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
    if args.format == "md" or args.section == "all":
        return _submission_report(args, result) if args.format == "md" else result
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
    if args.format == "json":
        return data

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


def command_admin_list(args):
    return cli_api(args).get(query("/submissions", status=args.status, limit=args.limit, cursor=args.cursor))


def command_review(args):
    reject(not (args.reason or "").strip(), "审核需要 --reason", code="REASON_REQUIRED")
    path = "/submissions/" + segment(args.submission_id)
    api = cli_api(args)
    assessment, revision = args.assessment_set_id, args.review_revision
    if assessment is None and revision is None:
        submission = api.get(path)
        assessment, revision = submission.get("assessment_set_id"), submission.get("review_revision")
    if not isinstance(assessment, str) or not assessment or type(revision) is not int or revision < 0:
        raise CliError(5, "MISSING_REVIEW_REVISION", "审核需要 assessment_set_id 与 review_revision")
    body = {"decision": args.decision, "reason": args.reason, "assessment_set_id": assessment,
            "review_revision": revision}
    if args.dry_run:
        return {"submission_id": args.submission_id, **body, "dry_run": True}
    return api.post(path + "/review", body, key=args.idempotency_key)


def command_doctor(args):

    api = cli_api(args)
    target = {"config": str(args.config), "mode": "managed" if args.remote or args.profile == "certified" else "local"}
    config = None
    try:
        config = _agent_config(args.config if args.config.is_file() else None)
    except CliError as error:
        target["error_code"] = error.code
    if config:
        target.update(_local_pi_target(config))
    use_config = target["mode"] == "local" and target.get("adapter") == "pi-local"
    gateway = target.pop("gateway") if use_config else _gateway_status()
    target.pop("gateway", None)
    gateway.update(model_id_configured=bool(target.get("model_id")), **_fields(target, ("model_id",)))
    harness = {"name": args.harness, "available": False, "version": None}
    try:
        harness.update(available=True, version=pi.pi_version())
    except CliError as error:
        harness["error_code"] = error.code
    diagnostics = {"api": api.base, "token_configured": bool(api.token), "token_source": args.token_source,
                   "reachable": False, "evaluation_api": False, "token_valid": None,
                   "harness": harness, "gateway": gateway, "evaluation_target": target,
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
        mode = target["mode"]
        check = {"profile": args.profile, "execution_mode": mode, "ready": False}
        try:
            reject(gateway.get("endpoint_matches_config") is False,
                   "网关与配置不一致", code="MODEL_GATEWAY_MISMATCH")
            reject(diagnostics["token_valid"] is not True,
                   "需要有效令牌", code=diagnostics.get("auth_check_error", "AUTH_REQUIRED"))
            plan = _create_plan(api, args, mode, dry_run=True, config=config)
            check.update(_fields(plan, PLAN_CONTEXT_FIELDS), **(plan.get("admission") or {"ready": True}))
        except (CliError, FileNotFoundError) as error:
            check["error_code"] = error.code if isinstance(error, CliError) else "CONFIG_REQUIRED"
        diagnostics["profile_check"] = check
    return diagnostics


def command_request(args):
    parts = urlsplit(args.path)
    path = unquote(parts.path)
    if (not parts.path.startswith("/") or parts.scheme or parts.netloc or parts.fragment
            or "\\" in path or any(piece in {"", ".", ".."} for piece in path.split("/")[1:])):
        raise CliError(2, "INVALID_PATH", "请输入评测 API 资源路径，例如 /datasets")
    return cli_api(args).get(args.path)
