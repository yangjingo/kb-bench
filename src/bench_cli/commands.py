"""KB-Bench commands for evaluation, evidence and results."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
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
from .transport import Api, CliError, emit, json_bytes, query, segment

if __package__.startswith('src.'):
    from src.harness import pi
else:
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


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("必须是正整数")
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


def planning(parser, *, run=False):
    parser.add_argument("-c", "--config", type=Path, help="AgentConfig YAML 或 JSON 文件")
    parser.add_argument("--profile", choices=PROFILES, help="评测 Profile，默认 smoke")
    parser.add_argument("--baseline", help="固定已有受控回归评测的评分版本")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--local", dest="execution_mode", action="store_const", const="local")
    modes.add_argument("--remote", dest="execution_mode", action="store_const", const="managed")
    if run:
        parser.add_argument("--plan", help="已冻结的计划 ID")
        parser.add_argument("--wait", action="store_true", help="等待远程评测或本地提交评分完成")
    else:
        parser.add_argument("-d", "--dataset", default="")
        parser.add_argument("--filter", default="", help="过滤条件 JSON 对象")
        modes.add_argument("--external", dest="execution_mode", action="store_const", const="external")
        parser.add_argument("--dry-run", action="store_true", help="请求无副作用的计划预览")
    parser.add_argument("--tasks", action="store_true", help="预览中显示冻结任务题面")
    parser.add_argument("--idempotency-key", help="网络重试时复用同一个键")


def progress_flags(parser):
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--progress", dest="progress", action="store_true", help="在 stderr 显示 Trial 进度和等待重试提示")
    mode.add_argument("--quiet", dest="progress", action="store_false", help="隐藏运行进度，保留错误输出")
    parser.set_defaults(progress=None)


def register(commands):
    def add(name, help_text, action):
        parser = commands.add_parser(name, help=help_text)
        common(parser)
        parser.set_defaults(action=action)
        return parser

    doctor = add("doctor", "检查服务、令牌、Pi 与网关配置", command_doctor)
    doctor.add_argument("--harness", choices=("pi",), default="pi", help=argparse.SUPPRESS)
    doctor.add_argument("--profile", choices=PROFILES, help="通过服务端预览校验指定 Profile")
    doctor.add_argument("-d", "--dataset", default="", help="校验 Profile 时指定冻结数据集")
    doctor.add_argument("-c", "--config", type=Path, default=Path("agent.yaml"), help="校验 Profile 使用的 AgentConfig")
    doctor.add_argument("--remote", action="store_true", help="校验托管执行条件")
    listing = add("list", "列出冻结数据集及其可用 Profile", command_list)
    paging(listing)
    listing.add_argument("--detail", metavar="DATASET", help="查看单个数据集的详情")
    download = add("download", "下载并校验冻结快照", command_download)
    download.add_argument("-d", "--dataset", default="")
    download.add_argument("--dir", dest="target_dir")
    download.add_argument("--dry-run", action="store_true")
    evaluate = add("eval", "预览评测，或执行、上传并等待评分", command_eval)
    evaluate.add_argument("-c", "--config", type=Path, help="AgentConfig 文件，默认 agent.yaml")
    evaluate.add_argument("-d", "--dataset", default="", help="数据集及版本 track@version")
    evaluate.add_argument("--profile", choices=PROFILES, help="评测 Profile，默认 smoke")
    evaluate.add_argument("--repeat", type=positive_int, help="同题重复运行次数，默认使用冻结配置")
    evaluate.add_argument("--seed", type=int, help="支持种子的运行器使用的起始种子")
    evaluate.add_argument("--execute", action="store_true", help="执行并等待评分。省略时只做预览或本地校验")
    mode = evaluate.add_mutually_exclusive_group()
    mode.add_argument("--remote", action="store_true", help="使用托管运行器")
    mode.add_argument("--bundle", type=Path, help="校验已有证据目录，搭配 --execute 提交")
    mode.add_argument("--plan-file", type=Path, help="冻结外部作答计划并保存到该文件")
    evaluate.add_argument("--out-dir", type=Path, help="本地执行的证据目录")
    evaluate.add_argument("--tasks", action="store_true", help="预览时显示题面")
    evaluate.add_argument("--filter", default="", help="capability 题目过滤条件")
    evaluate.add_argument("--baseline", help="托管 regression 的比较基线")
    evaluate.add_argument("--timeout", type=positive_int, help="执行后的等待秒数，默认 180")
    evaluate.add_argument("--idempotency-key", help=argparse.SUPPRESS)
    progress_flags(evaluate)
    bundle = add("bundle", "将外部作答打包为证据目录", command_bundle)
    bundle.add_argument("results", nargs="?", help="逐题 results.jsonl")
    bundle.add_argument("bundle_dir", nargs="?", type=Path, help=argparse.SUPPRESS)
    bundle.add_argument("--plan", type=Path, help="eval --plan-file 生成的计划文件")
    bundle.add_argument("--out-dir", type=Path, help="新的证据目录")
    bundle.add_argument("--trace-template", type=Path, metavar="FILE", help="写出 Trace JSONL 模板")
    bundle.add_argument("--traces", type=Path, metavar="FILE", help="将本地记录的 Trace JSONL 转换并加入证据束")
    submission = add("submission", "查看状态、评分、审核或授权轨迹", command_submission)
    submission.add_argument("submission_id", metavar="ID", help="提交 ID 或托管执行的 Evaluation ID")
    submission.add_argument("--section", choices=("all", "status", "score", "trace", "review"), default="all")
    submission.add_argument("--task", help="查看轨迹时指定题目 ID")
    submission.add_argument("--repeat-index", type=positive_int, help="定位该题的轮次")
    submission.add_argument("--format", choices=("json", "md"), default="json")
    submission.add_argument("--wait", action="store_true", help="等待评分完成")
    submission.add_argument("--timeout", type=positive_int, default=180, help="等待评分的秒数")
    submission.add_argument("--failed-only", action="store_true", help="托管评分附带失败题明细")
    submission.add_argument("--show-answers", action="store_true", help="授权后查看错题作答和标准答案")
    leaderboard = add("leaderboard", "查询榜单，按评测条件取前 N 名", command_leaderboard)
    leaderboard.add_argument("--dataset")
    leaderboard.add_argument("--profile", choices=PROFILES)
    leaderboard.add_argument("--board", help="多个条件分组时指定要查看的榜单组")
    leaderboard.add_argument("--top", type=positive_int, help="返回榜单前 N 名")
    leaderboard.add_argument("--verified-only", action="store_true", help="仅显示审核通过的条目")
    leaderboard.add_argument("--max-p95-ms", type=int, help=argparse.SUPPRESS)
    leaderboard.add_argument("--cost-currency", help=argparse.SUPPRESS)
    leaderboard.add_argument("--max-total-cost", type=float, help=argparse.SUPPRESS)
    paging(leaderboard)
    init = add("init-agent", "探测 Pi 版本并生成 AgentConfig", command_init_agent)
    init.add_argument("--harness", choices=("pi",), default="pi")
    init.add_argument("--model", help="必填，显式指定被评测模型的精确 ID")
    init.add_argument("--model-name", help="榜单显示名，默认使用模型 ID")
    init.add_argument("--provider", help="模型供应商；模型 ID 无供应商前缀时必填")
    init.add_argument("--gateway-url", help="确认并固定本次评测的 OpenAI 兼容 API 根地址")
    init.add_argument("--out", type=Path, default=Path("agent.yaml"), help="输出文件，默认 agent.yaml")


def register_migrations(commands, selected):
    def add(name, action):
        parser = commands.add_parser(name)
        common(parser)
        parser.set_defaults(action=action)
        return parser

    if selected == "info":
        add("info", command_info).add_argument("-d", "--dataset", default="")
    elif selected == "plan":
        planning(add("plan", command_plan))
    elif selected == "run":
        _register_run(add("run", command_run))
    elif selected == "validate":
        validate = add("validate", command_validate)
        validate.add_argument("results")
        validate.add_argument("--plan")
        validate.add_argument("-d", "--dataset", default="")
        validate.add_argument("--server", action="store_true")
        validate.add_argument("--report", action="store_true", help="输出证据执行摘要")
    elif selected == "submit":
        submit = add("submit", command_submit)
        submit.add_argument("results", metavar="BUNDLE")
        submit.add_argument("--plan", required=True)
        submit.add_argument("--idempotency-key")
        submit.add_argument("--dry-run", action="store_true")
        submit.add_argument("--wait", action="store_true")
        submit.add_argument("--timeout", type=positive_int, default=180)
        progress_flags(submit)
    elif selected == "report":
        report = add("report", command_report)
        report.add_argument("--submission", required=True, dest="submission_id")
        report.add_argument("--format", choices=("md", "json"), default="md")
    elif selected == "status":
        status = add("status", command_status)
        status.add_argument("evaluation")
        status.add_argument("--wait", action="store_true")
        status.add_argument("--timeout", type=positive_int, default=180)
    elif selected == "results":
        result = add("results", command_results)
        result.add_argument("evaluation")
        result.add_argument("--failed-only", action="store_true")
    elif selected == "trace":
        trace = add("trace", command_trace)
        trace.add_argument("evaluation")
        trace.add_argument("--task", required=True)
        trace.add_argument("--repeat-index", type=positive_int)


def _register_run(run):
    planning(run, run=True)
    run.add_argument("-d", "--dataset", default="")
    run.add_argument("--filter", default="", help="过滤条件 JSON 对象")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--timeout", type=positive_int, default=180, help="等待评测或评分完成的秒数")
    run.add_argument("--out-dir", type=Path, help="本地 runner 的证据束输出目录")
    run.add_argument("--submit", action="store_true", help="本地校验后上传并提交评分")
    progress_flags(run)


def register_experimental(commands):
    def add(name, help_text, action):
        parser = commands.add_parser(name, help=help_text)
        common(parser)
        parser.set_defaults(action=action)
        return parser

    compare = add("compare", "对比两次评测", command_compare)
    compare.add_argument("base", metavar="BASE_OR_CANDIDATE")
    compare.add_argument("candidate", nargs="?")
    compare.add_argument("--fail-on-regression", action="store_true", help="显式检查回归门禁，未通过时返回退出码 9")
    compare.add_argument("--limit", type=positive_int, help="逐题变化的单页条数")
    compare.add_argument("--cursor", help="逐题变化的分页游标")
    admin = commands.add_parser("admin", help="查看待审提交与审核评分")
    common(admin)
    admin_commands = admin.add_subparsers(dest="admin_command", required=True)
    admin_list = admin_commands.add_parser("list", help="按状态列出提交")
    common(admin_list)
    paging(admin_list)
    admin_list.add_argument("--status", default="pending", choices=("pending", "verified", "rejected", "all"))
    admin_list.set_defaults(action=command_admin_list)
    review = admin_commands.add_parser("review", help="按提交 ID 审核评分")
    common(review)
    review.add_argument("submission_id")
    review.add_argument("decision", choices=("verify", "reject"))
    review.add_argument("--reason", required=True)
    review.add_argument("--assessment-set-id")
    review.add_argument("--review-revision", type=int)
    review.add_argument("--idempotency-key")
    review.add_argument("--dry-run", action="store_true")
    review.set_defaults(action=command_review)
    add("request", "读取评测 API", command_request).add_argument("path", help="资源 GET 路径，如 /datasets")


def connection_args(args):
    if not hasattr(args, "api"):
        args.api = os.environ.get("KB_SITE_API", "")
    if not hasattr(args, "token"):
        args.token = os.environ.get("KB_API_TOKEN", "")
        args.token_source = "env" if args.token else "missing"
    else:
        args.token_source = "flag" if args.token else "missing"


def cli_api(args):
    return Api(args.api or DEFAULT_API, args.token)


def _evaluation_path(evaluation):
    return "/evaluations/" + segment(evaluation)


def _dataset_path(dataset):
    if any(char in dataset for char in ("/", "\\", ":")) or Path(dataset).is_file():
        raise CliError(2, "LOCAL_DATASET", "冻结评测集使用 track@version")
    track, separator, version = dataset.partition("@")
    if not track or (separator and (not version or "@" in version)):
        raise CliError(2, "INVALID_DATASET", "数据集使用 track@version")
    return "/datasets/" + segment(dataset)


def _dataset(api, value):
    configured = os.environ.get("KB_DEFAULT_DATASET", "")
    reference = value or configured
    if reference:
        _dataset_path(reference)
        if "@" in reference:
            return reference
        return _latest_dataset(api, reference)
    for track in ("knowledge", "demo950"):
        try:
            return _latest_dataset(api, track)
        except CliError as error:
            if error.code != "DATASET_NOT_FOUND":
                raise
    raise CliError(4, "DATASET_NOT_FOUND", "找不到可用的默认冻结评测集")


def _latest_dataset(api, track):
    cursor = None
    visited = set()
    versions = []
    while True:
        page = api.get(query("/datasets", track=track, status="frozen", limit=50, cursor=cursor))
        for item in _items(page):
            version = item.get("version")
            if item.get("track") == track and item.get("status") == "frozen" and isinstance(version, str) and version:
                versions.append(version)
        cursor = page.get("next_cursor")
        if not cursor:
            break
        if not isinstance(cursor, str) or cursor in visited:
            raise CliError(7, "INVALID_RESPONSE", "服务返回无效分页游标")
        visited.add(cursor)
    if not versions:
        raise CliError(4, "DATASET_NOT_FOUND", f"找不到已冻结的数据集 {track}")
    return f"{track}@{max(versions, key=lambda version: (_ver_key(version), version))}"


def _items(data):
    items = data.get("items")
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise CliError(7, "INVALID_RESPONSE", "服务未返回有效的列表页")
    return items


def command_list(args):
    if args.detail:
        args.dataset = args.detail
        return command_info(args)
    data = cli_api(args).get(query("/datasets", status="frozen", limit=args.limit, cursor=args.cursor))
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


def command_info(args):
    if args.dataset and Path(args.dataset).is_file():
        return {"source": "local", **collect_info(args.dataset)}
    api = cli_api(args)
    return api.get(_dataset_path(_dataset(api, args.dataset)))


def command_download(args):
    api = cli_api(args)
    dataset = _dataset(api, args.dataset)
    path = _dataset_path(dataset)
    destination = Path(args.target_dir or dataset.replace("@", "-"))
    return download_dataset(api.get(path + "/manifest"), destination, dry_run=args.dry_run)


def _agent_config(path):
    if path is None:
        raise CliError(2, "CONFIG_REQUIRED", "请通过 -c 指定 AgentConfig")
    import yaml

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

    base = os.environ.get("VERIFY_LM_BASE_URL", "").strip()
    key = os.environ.get("VERIFY_LM_API_KEY", "").strip()
    gateway = {"base_url_configured": bool(base and not base.startswith("<")),
               "api_key_configured": bool(key and not key.startswith("<")),
               "protocol": pi.PI_GATEWAY_PROTOCOL, "verification": "configuration_only"}
    actual = None
    if gateway["base_url_configured"]:
        try:
            url, host = pi.gateway_endpoint(base)
            gateway["host"] = host
            actual = pi.endpoint_digest(url)
        except CliError as error:
            gateway["error_code"] = error.code
    if expected_endpoint is not None:
        gateway["endpoint_matches_config"] = actual == expected_endpoint
    return gateway


def _local_pi_target(config):
    model = config["model"]
    harness = config["harness"]
    return {"model_id": model.get("snapshot"), "provider": model.get("provider"),
            "adapter": harness.get("adapter"), "gateway": _gateway_status(harness.get("pi_gateway_digest"))}


def command_init_agent(args):
    import yaml


    model = (args.model or "").strip()
    if not model:
        raise CliError(2, "MODEL_ID_REQUIRED", "缺少精确模型 ID")
    provider = (args.provider or (model.split("/", 1)[0] if "/" in model else "")).strip()
    if not provider:
        raise CliError(2, "MODEL_PROVIDER_REQUIRED", "模型 ID 无供应商前缀时请用 --provider 指定模型供应商")
    gateway = pi.gateway_endpoint(args.gateway_url) if args.gateway_url else None
    revision = pi.pi_version()
    config = {
        "schema_version": "agent_config/v2",
        "model": {"name": (args.model_name or "").strip() or model, "provider": provider, "snapshot": model},
        "harness": {"name": "Pi", "revision": revision, "adapter": "pi-local"},
    }
    if gateway:
        config["harness"]["pi_gateway_digest"] = pi.endpoint_digest(gateway[0])
    yaml_content = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
    try:
        with args.out.open("x", encoding="utf-8") as output:
            output.write(yaml_content)
    except FileExistsError:
        raise CliError(5, "DESTINATION_EXISTS", "AgentConfig 已存在，请为 --out 指定一个新文件",
                       details={"path": str(args.out)}) from None
    target = _local_pi_target(config)
    if gateway:
        target["gateway"]["confirmed_host"] = gateway[1]
    return {"config": str(args.out), "model": config["model"], "harness": config["harness"], "evaluation_target": target}


def _reject_credentials(config):
    if isinstance(config, list):
        for value in config:
            _reject_credentials(value)
    if isinstance(config, dict):
        for key, value in config.items():
            if not isinstance(key, str):
                raise CliError(2, "INVALID_AGENT_CONFIG", "AgentConfig 键必须是字符串")
            if key.lower().replace("-", "_") in {"api_key", "token", "password", "secret", "authorization", "cookie"}:
                raise CliError(2, "CONFIG_CONTAINS_CREDENTIAL", "AgentConfig 不接受内联凭据，请使用凭据引用")
            _reject_credentials(value)


def _filters(raw):
    if not raw:
        return {}
    if raw.lstrip().startswith("{"):
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise CliError(2, "INVALID_FILTER", "filter 应为 JSON 对象")
        return value
    pairs = [term.partition("=") for term in raw.split(",")]
    if any(not separator or not key.strip() or not value.strip() for key, separator, value in pairs):
        raise CliError(2, "INVALID_FILTER", "filter 使用 JSON 对象或 key=value")
    return {key.strip(): value.strip() for key, _, value in pairs}


def _plan_body(api, args, mode, config=None):
    profile = args.profile or "smoke"
    if profile == "certified" and (mode != "managed" or args.filter):
        raise CliError(2, "INVALID_CERTIFIED_PLAN", "certified 需要 --remote，且不能使用自选过滤条件")
    if args.baseline and (profile != "regression" or mode != "managed"):
        raise CliError(2, "INVALID_REGRESSION_BASELINE", "--baseline 需要 --profile regression --remote")
    if config is None:
        config = _agent_config(args.config)
    filters = _filters(args.filter)
    dataset = _dataset(api, args.dataset)
    _dataset_path(dataset)
    body = {"dataset": dataset, "profile": profile, "execution_mode": mode, "agent_config": config, "filters": filters}
    if args.baseline:
        body["baseline_evaluation_id"] = args.baseline
    if getattr(args, "repeat", None) is not None:
        body["repeat_count"] = args.repeat
    if getattr(args, "seed", None) is not None:
        body["seed"] = args.seed
    return body


def _create_plan(api, args, mode, dry_run, config=None):
    body = _plan_body(api, args, mode, config)
    key = f"{args.idempotency_key}:plan" if args.idempotency_key and not dry_run else None
    if dry_run:
        body["dry_run"] = True
    result = api.post("/evaluations/plan", body, key=key)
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
    for field in ("dataset", "profile"):
        result.setdefault(field, body[field])
    return result


def command_plan(args):
    return _create_plan(cli_api(args), args, args.execution_mode or "local", args.dry_run)


def command_eval(args):
    if args.repeat is not None and args.repeat > 20:
        raise CliError(2, "INVALID_ARGUMENT", "--repeat 最大为 20")
    if args.seed is not None and not 0 <= args.seed <= 2**31 - 20:
        raise CliError(2, "INVALID_ARGUMENT", "--seed 超出支持范围")
    if args.timeout is not None and not args.execute:
        raise CliError(2, "INVALID_ARGUMENT", "--timeout 用于执行后的等待")
    if args.tasks and (args.execute or args.bundle or args.plan_file):
        raise CliError(2, "INVALID_ARGUMENT", "--tasks 用于计划预览")
    args.timeout = args.timeout or 180
    args.wait = args.execute
    if args.bundle:
        if (args.config or args.dataset or args.profile or args.filter or args.baseline or args.out_dir
                or args.repeat is not None or args.seed is not None):
            raise CliError(2, "INVALID_ARGUMENT", "证据束已绑定评测配置，请只指定 --bundle 及是否执行提交")
        _, _, report = validate_bundle(args.bundle)
        data = {**report, "bundle": str(args.bundle), "valid": True}
        if not args.execute:
            return data
        return {**data, **_submit(cli_api(args), args.bundle, report["plan_id"], args)}

    args.config = args.config or Path("agent.yaml")
    mode = "managed" if args.remote else "local"
    if args.out_dir and (not args.execute or args.remote):
        raise CliError(2, "INVALID_ARGUMENT", "--out-dir 用于实际本地执行")
    if args.plan_file:
        if args.execute:
            raise CliError(2, "INVALID_ARGUMENT", "--plan-file 只冻结外部作答计划")
        if args.plan_file.exists() or args.plan_file.is_symlink():
            raise CliError(5, "DESTINATION_EXISTS", "外部计划文件已存在")
        if not args.plan_file.parent.is_dir():
            raise CliError(4, "FILE_NOT_FOUND", "外部计划文件的父目录不存在")
        plan = _create_plan(cli_api(args), args, "external", dry_run=False)
        with args.plan_file.open("xb") as target:
            target.write(json_bytes(plan) + b"\n")
        return {**_plan_context(plan), "plan_id": plan.get("plan_id"), "plan_file": str(args.plan_file)}
    if not args.execute:
        return _create_plan(cli_api(args), args, mode, dry_run=True)

    api = cli_api(args)
    if not args.remote:
        return _run_local(api, args, submit=True)
    context, created = _start_managed_run(api, args)
    evaluation_id = created.get("evaluation_id")
    if not isinstance(evaluation_id, str) or not evaluation_id:
        raise CliError(7, "INVALID_RESPONSE", "服务未返回 evaluation_id")
    return {**context, **created, **_wait_for_evaluation_score(api, evaluation_id, args.timeout,
                                                             progress=args.progress is True)}


def _plan_context(plan):
    return {field: plan[field] for field in PLAN_CONTEXT_FIELDS if field in plan}


def command_run(args):
    if args.plan and (args.config or args.dataset or args.profile or args.filter or args.baseline):
        raise CliError(2, "INVALID_ARGUMENT", "--plan 已绑定配置、数据集、Profile 和基线")
    if args.plan and args.dry_run:
        raise CliError(2, "INVALID_ARGUMENT", "已有计划无需预览，请使用 plan --dry-run 查看新计划")
    if args.wait and args.dry_run:
        raise CliError(2, "INVALID_ARGUMENT", "--wait 与 --dry-run 不能同时使用")
    if args.submit and (args.execution_mode == "managed" or args.dry_run):
        raise CliError(2, "INVALID_ARGUMENT", "--submit 用于实际本地执行")
    if not args.plan and args.config is None:
        raise CliError(2, "CONFIG_REQUIRED", "请提供 --plan 或 -c AgentConfig")
    mode = args.execution_mode or "local"
    api = cli_api(args)
    if args.dry_run:
        return _create_plan(api, args, mode, dry_run=True)
    if mode == "local":
        if args.wait and not args.submit:
            raise CliError(2, "INVALID_ARGUMENT", "本地执行的 --wait 需要 --submit")
        if args.plan:
            raise CliError(2, "INVALID_LOCAL_RUN", "本地运行需要 -c AgentConfig 和公开 Profile")
        return _run_local(api, args, submit=args.submit)
    if args.out_dir:
        raise CliError(2, "INVALID_ARGUMENT", "--out-dir 用于本地执行")
    context, created = _start_managed_run(api, args, args.plan)
    if not args.wait:
        return {**context, **created}
    evaluation = created.get("evaluation_id")
    if not isinstance(evaluation, str) or not evaluation:
        raise CliError(7, "INVALID_RESPONSE", "服务未返回 evaluation_id")
    return {**context, **_wait(api, evaluation, created, args.timeout, progress=args.progress is True)}


def _start_managed_run(api, args, plan_id=None):
    context = {}
    if not plan_id:
        plan = _create_plan(api, args, "managed", dry_run=False)
        context = _plan_context(plan)
        plan_id = plan.get("plan_id")
        if not isinstance(plan_id, str) or not plan_id:
            raise CliError(7, "INVALID_RESPONSE", "服务未返回 plan_id")
    created = api.post("/evaluations", {"plan_id": plan_id}, key=args.idempotency_key)
    return context, created


def _run_local(api, args, *, submit):
    if args.profile == "certified":
        raise CliError(2, "INVALID_LOCAL_RUN", "本地运行需要 -c AgentConfig 和公开 Profile")
    config = _agent_config(args.config)
    adapter = config["harness"].get("adapter")
    if not isinstance(adapter, str) or not adapter:
        raise CliError(2, "ADAPTER_REQUIRED", "本地执行需要配置 harness.adapter")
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
    if not callable(runner):
        raise CliError(5, "INVALID_LOCAL_RUNNER", "runner 入口必须可调用")
    if args.out_dir and (args.out_dir.exists() or args.out_dir.is_symlink()):
        raise CliError(5, "DESTINATION_EXISTS", "证据束输出目录已存在")

    plan = _create_plan(api, args, "local", dry_run=False, config=config)
    plan_id = plan.get("plan_id")
    digest = plan.get("dataset_digest")
    if not isinstance(plan_id, str) or not plan_id or not isinstance(digest, str):
        raise CliError(7, "INVALID_RESPONSE", "本地运行需要服务返回 plan_id 和 dataset_digest")
    destination = args.out_dir or Path("outputs") / segment(plan_id)
    if destination.exists() or destination.is_symlink():
        raise CliError(5, "DESTINATION_EXISTS", "证据束输出目录已存在", details={"plan_id": plan_id})
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as directory:
        bundle = Path(directory) / "bundle"
        bundle.mkdir()
        progress_token = show_progress.set(args.progress is not False)
        redaction_token = trace_redaction_secrets.set(trace_secrets(args.token))
        started = time.monotonic()
        try:
            with (open(os.devnull, "w") if args.progress is False else nullcontext(sys.stderr)) as diagnostics:
                with redirect_stdout(diagnostics), redirect_stderr(diagnostics):
                    runner(plan, bundle)
        except CliError:
            raise
        except Exception as error:
            if getattr(error, "winerror", None) == 4551:
                raise CliError(5, "WINDOWS_EXECUTION_BLOCKED", "Windows 策略拦截了本地 runner",
                               details={"plan_id": plan_id}) from None
            raise CliError(8, "LOCAL_RUN_FAILED", "本地 runner 执行失败",
                           details={"plan_id": plan_id, "error_type": type(error).__name__}) from None
        finally:
            trace_redaction_secrets.reset(redaction_token)
            show_progress.reset(progress_token)
        duration_ms = round((time.monotonic() - started) * 1000)
        _, manifest, report = validate_bundle(bundle, plan_id)
        if report["dataset_digest"] != digest:
            raise CliError(5, "DATASET_DIGEST_MISMATCH", "证据束与冻结数据集摘要不符")
        expected = plan.get("expected_trials")
        if type(expected) is int and expected != report["trials"]:
            raise CliError(5, "TRIAL_COUNT_MISMATCH", "本地证据束的 Trial 总数与计划不符")
        if any(manifest.get(field) != plan.get(field) for field in BUNDLE_CONTEXT_FIELDS):
            write_bundle_manifest(bundle, plan_id, digest, [item["path"] for item in manifest["files"]], plan=plan)
            _, _, report = validate_bundle(bundle, plan_id)
        bundle.rename(destination)
    result = {**report, **_plan_context(plan), "bundle": str(destination), "duration_ms": duration_ms}
    if not submit:
        return result
    try:
        submitted = _submit(api, destination, plan_id, args)
    except CliError as error:
        details = {"plan_id": plan_id, "bundle": str(destination)}
        if isinstance(error.details, dict):
            details.update(error.details)
        elif error.details is not None:
            details["response"] = error.details
        error.details = details
        raise
    return {**result, **submitted}


def _wait(api, evaluation, result, timeout, *, progress=False):
    return _wait_for_status(api, _evaluation_path(evaluation), result, timeout, {"evaluation_id": evaluation},
                            completed="completed", failed_code="EVALUATION_FAILED", label="评测", progress=progress)


def _wait_for_status(api, path, result, timeout, identity, *, completed, failed_code, label, progress=False,
                     status_field="status"):
    deadline = time.monotonic() + timeout
    failed = {"failed", "cancelled"}
    last_status = None
    while True:
        status = result.get(status_field)
        if status_field != "status" and result.get("status") in failed:
            status = result["status"]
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
                raise CliError(error.exit_code, error.code, str(error),
                               details={**identity, "response": error.details}) from None
            if isinstance(error.details, dict):
                retry_after = error.details.get("retry_after_seconds")
                if type(retry_after) is int and retry_after > 0:
                    delay = retry_after
            if progress:
                print(f"{label}查询将重试，间隔 {delay}s", file=sys.stderr, flush=True)
        if result.get(status_field) != completed and result.get(status_field) not in failed and result.get("status") not in failed:
            time.sleep(max(0, min(delay, deadline - time.monotonic())))


def _wait_for_evaluation_score(api, evaluation_id, timeout, *, progress=False, failed_only=False):
    path = query(_evaluation_path(evaluation_id) + "/results", failed_only="true" if failed_only else None)
    return _wait_for_status(api, path, {}, timeout, {"evaluation_id": evaluation_id}, completed="scored",
                            failed_code="EVALUATION_FAILED", label="托管评分", progress=progress,
                            status_field="scoring_status")


def command_status(args):
    api = cli_api(args)
    path = _evaluation_path(args.evaluation)
    if args.wait:
        return _wait(api, args.evaluation, {}, args.timeout)
    return api.get(path)


def command_results(args):
    path = _evaluation_path(args.evaluation) + "/results"
    return cli_api(args).get(query(path, failed_only="true" if args.failed_only else None))


def command_trace(args):
    api = cli_api(args)
    path = _evaluation_path(args.evaluation) + "/trials"
    cursor = None
    visited = set()
    matches = []
    while True:
        page = api.get(query(path, task_id=args.task, repeat_index=args.repeat_index, cursor=cursor, limit=50))
        for item in _items(page):
            if item.get("task_id") == args.task and (args.repeat_index is None or item.get("repeat_index") == args.repeat_index):
                matches.append(item)
        if len(matches) > 1:
            raise CliError(5, "AMBIGUOUS_TRIAL", "指定 --repeat-index 以定位唯一 Trial")
        cursor = page.get("next_cursor")
        if not cursor:
            break
        if not isinstance(cursor, str) or cursor in visited:
            raise CliError(7, "INVALID_RESPONSE", "服务返回无效分页游标")
        visited.add(cursor)
    if not matches:
        raise CliError(4, "TRIAL_NOT_FOUND", "未找到可访问的 Trial")
    trial = matches[0].get("trial_id")
    if not isinstance(trial, str) or not trial:
        raise CliError(7, "INVALID_RESPONSE", "服务未返回有效 trial_id")
    return api.get("/trials/" + segment(trial) + "/trace")


def command_compare(args):
    base, candidate = (args.base, args.candidate) if args.candidate else (None, args.base)
    result = cli_api(args).get(query("/evaluations/compare", base=base, candidate=candidate,
                                     cursor=args.cursor, limit=args.limit))
    if not args.fail_on_regression:
        return result
    gate = result.get("regression_gate")
    if gate is not None:
        if gate.get("status") == "passed":
            return result
        if gate.get("status") == "failed":
            raise CliError(9, "REGRESSION_GATE_FAILED", "配对分数低于冻结门禁阈值", details=result)
        raise CliError(5, gate.get("reason_code") or "REGRESSION_GATE_UNAVAILABLE", "无法按冻结条件判定回归门禁",
                       details=result)
    delta = result.get("paired_delta")
    if type(delta) not in (float, int) or result.get("comparable") is False:
        raise CliError(5, "INCOMPARABLE_EVALUATIONS", "没有可用于门禁的配对差值")
    if delta < 0:
        raise CliError(9, "REGRESSION_GATE_FAILED", "配对分数下降", details=result)
    return result


def command_leaderboard(args):
    api = cli_api(args)
    if args.top and args.top > 200:
        raise CliError(2, "INVALID_ARGUMENT", "--top 最大为 200")
    if args.top and args.cursor and args.board:
        raise CliError(2, "INVALID_ARGUMENT", "--top 从榜首读取，请省略 --cursor")
    cost = args.max_total_cost
    currency = args.cost_currency.upper() if args.cost_currency else None
    if ((cost is not None and (not math.isfinite(cost) or cost < 0 or currency is None))
            or (currency is not None and (len(currency) != 3 or not currency.isascii() or not currency.isalpha()))):
        raise CliError(2, "INVALID_ARGUMENT", "费用筛选需要有效的三字母币种和非负上限")
    if args.max_p95_ms is not None and args.max_p95_ms < 0:
        raise CliError(2, "INVALID_ARGUMENT", "延迟上限必须为非负整数")
    if args.board:
        if args.dataset or args.profile:
            raise CliError(2, "INVALID_ARGUMENT", "--board 已定位榜单组")
        board_id = args.board
    else:
        if (args.verified_only and not args.top) or args.max_p95_ms is not None or currency:
            raise CliError(2, "INVALID_ARGUMENT", "筛选条目需要先用 --board 指定榜单组")
        if not args.dataset or not args.profile:
            raise CliError(2, "INVALID_ARGUMENT", "请用 --dataset 与 --profile 发现榜单组")
        dataset = _dataset(api, args.dataset)
        _dataset_path(dataset)
        groups = api.get(query("/leaderboards", dataset=dataset, profile=args.profile, limit=args.limit, cursor=args.cursor))
        if not args.top:
            return groups
        items = _items(groups)
        if not items:
            return {"items": [], "next_cursor": None}
        if len(items) != 1 or groups.get("next_cursor") or args.cursor:
            ranked = []
            for group in items:
                board = group.get("board_id")
                entries = api.get(query("/leaderboards/" + segment(board) + "/entries", limit=args.top,
                                        verified_only="true" if args.verified_only else None))
                ranked.append({**group, "entries": _items(entries)})
            return {**groups, "items": ranked, "top_per_group": args.top}
        board_id = items[0].get("board_id")
    return api.get(query("/leaderboards/" + segment(board_id) + "/entries",
                         limit=args.top or args.limit, cursor=args.cursor, verified_only="true" if args.verified_only else None,
                         max_p95_ms=args.max_p95_ms, cost_currency=currency, max_total_cost=cost))


def command_validate(args):
    if args.report:
        if args.server or args.dataset:
            raise CliError(2, "INVALID_ARGUMENT", "--report 查看本地证据束")
        return _local_validation(args)
    if not args.plan:
        if args.server:
            raise CliError(2, "PLAN_REQUIRED", "--server 需要 --plan")
        report = validate_results(args.results, spec=args.dataset)
        if not report["valid"]:
            raise CliError(2, "INVALID_METRICS", "指标校验失败", details=report)
        return report
    if args.dataset:
        raise CliError(2, "INVALID_ARGUMENT", "证据束的评测集由 --plan 确定")
    if args.server:
        return upload_bundle(cli_api(args), Path(args.results), args.plan, validation_only=True)
    return _local_validation(args)


def command_bundle(args):
    if args.trace_template is not None:
        if args.results or args.bundle_dir or args.plan or args.out_dir or args.traces:
            raise CliError(2, "INVALID_ARGUMENT", "--trace-template FILE 单独使用")
        if __package__.startswith('src.'):
            from src.kb_core.trace_protocol import trace_template
        else:
            from kb_core.trace_protocol import trace_template
        try:
            with args.trace_template.open("xb") as target:
                target.write(json_bytes(trace_template()) + b"\n")
        except FileExistsError:
            raise CliError(5, "DESTINATION_EXISTS", "Trace 模板文件已存在") from None
        return {"trace_template": str(args.trace_template), "schema_version": "kb-client-trace/1"}
    if args.results == "report" and args.bundle_dir is not None:
        print("kb-bench bundle report 已并入 eval --bundle DIR。旧入口仅保留一个发布周期。", file=sys.stderr)
        if args.plan or args.out_dir or args.traces:
            raise CliError(2, "INVALID_ARGUMENT", "用 bundle report BUNDLE 直接检查已有证据目录")
        _, _, summary = validate_bundle(args.bundle_dir)
        if args.json:
            return {"bundle": str(args.bundle_dir), **summary}
        failed = summary["failed_tasks"]
        lines = [f"证据束 {args.bundle_dir}", f"计划 {summary['plan_id']}",
                 f"执行完成 {summary['trials'] - len(failed)}/{summary['trials']} · 失败 {len(failed)}"]
        lines.extend(f"- {item['task_id']} · 第 {item['repeat_index']} 轮 · {item['status']}" for item in failed)
        return "\n".join(lines)
    if args.bundle_dir is not None or not args.results or not args.plan or not args.out_dir:
        raise CliError(2, "INVALID_ARGUMENT", "用 bundle RESULTS --plan PLAN_FILE --out-dir DIR 生成证据目录")
    return prepare_bundle(Path(args.results), args.plan, args.out_dir, trace_path=args.traces,
                          secrets=trace_secrets(args.token))


def _local_validation(args):
    _, _, summary = validate_bundle(Path(args.results), args.plan)
    return {"valid": True, **summary}


def command_submit(args):
    if args.dry_run:
        if args.wait:
            raise CliError(2, "INVALID_ARGUMENT", "--dry-run 与 --wait 不能同时使用")
        return {**_local_validation(args), "dry_run": True}
    return _submit(cli_api(args), Path(args.results), args.plan, args)


def _submit(api, bundle, plan_id, args):
    created = upload_bundle(api, bundle, plan_id, validation_only=False, key=args.idempotency_key)
    if not args.wait:
        return created
    submission = created.get("submission_id")
    if not isinstance(submission, str) or not submission:
        raise CliError(7, "INVALID_RESPONSE", "服务未返回 submission_id")
    path = "/submissions/" + segment(submission)
    initial = created if created.get("summary") or created.get("status") != "scored" else {}
    final = _wait_for_status(api, path, initial, args.timeout, {"submission_id": submission},
                             completed="scored", failed_code="SCORING_FAILED", label="评分",
                             progress=args.progress is True)
    return {**created, **final}


def command_submission(args):
    api = cli_api(args)
    identity = args.submission_id
    managed = identity.startswith("eval_")
    if args.show_answers and args.section != "score":
        raise CliError(2, "INVALID_ARGUMENT", "--show-answers 用于 --section score")
    if (args.task or args.repeat_index) and args.section != "trace":
        raise CliError(2, "INVALID_ARGUMENT", "--task 和 --repeat-index 用于 --section trace")
    if args.section == "trace":
        if not args.task or args.wait or args.format == "md" or args.failed_only:
            raise CliError(2, "INVALID_ARGUMENT", "用 submission ID --section trace --task TASK 查询轨迹")
        args.evaluation = identity if managed else api.get("/submissions/" + segment(identity)).get("evaluation_id")
        if not args.evaluation:
            raise CliError(4, "TRACE_UNAVAILABLE", "该提交没有托管轨迹引用，可在管理员面板查看已导出的 MLflow 轨迹")
        return command_trace(args)
    if args.failed_only and not managed:
        raise CliError(2, "INVALID_ARGUMENT", "--failed-only 需要使用托管 Evaluation ID")
    if managed:
        path = query(_evaluation_path(identity) + "/results", failed_only="true" if args.failed_only else None)
        result = (_wait_for_evaluation_score(api, identity, args.timeout, failed_only=args.failed_only)
                  if args.wait else api.get(path))
    else:
        result = _read_submission(api, identity, args.wait, args.timeout)
    if args.section == "score":
        submission_id = result.get("submission_id") or (identity if not managed else None)
        assessment_id = result.get("assessment_set_id")
        if submission_id and assessment_id:
            scores = api.get(query(f"/submissions/{segment(submission_id)}/assessments",
                                   assessment_set_id=assessment_id, failed_only="true",
                                   show_answers="true" if args.show_answers else None))
            if args.show_answers and scores.get("answers_included") is not True:
                raise CliError(7, "ANSWER_REPORT_UNAVAILABLE", "当前服务未提供授权错题答案，请使用更新后的服务")
            result["wrong_tasks"] = [item for item in _items(scores) if item.get("pass") is False]
        elif args.show_answers:
            raise CliError(5, "ASSESSMENT_NOT_READY", "评分完成后才可查询错题答案")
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
    return {key: result[key] for key in ("submission_id", "evaluation_id", "plan_id", "content_digest",
                                        *PLAN_CONTEXT_FIELDS, *fields[args.section])
            if key in result}


def _read_submission(api, submission_id, wait, timeout):
    path = "/submissions/" + segment(submission_id)
    if wait:
        return _wait_for_status(api, path, {}, timeout, {"submission_id": submission_id},
                                completed="scored", failed_code="SCORING_FAILED", label="评分")
    return api.get(path)


def command_report(args):
    result = cli_api(args).get("/submissions/" + segment(args.submission_id))
    return _submission_report(args, result)


def _submission_report(args, result):
    data = {field: result[field] for field in (
        "plan_id", "status", "review_status", "assessment_set_id", "reviewed_set_id", "score_source",
        "dataset", "dataset_digest", "profile", "agent_config_id",
    ) if field in result}
    identity = result.get("submission_id") or result.get("evaluation_id") or args.submission_id
    id_field = "evaluation_id" if str(identity).startswith("eval_") else "submission_id"
    data[id_field] = identity
    summary = result.get("summary") or {}
    coverage = summary.get("coverage") or {}
    data["score"] = {key: summary.get(key) for key in ("overall", "passed", "total")}
    data["coverage"] = {key: coverage.get(key) for key in ("submitted", "expected", "rate")}
    if "wrong_tasks" in result:
        data["wrong_tasks"] = result["wrong_tasks"]
    if args.format == "json":
        return data

    def value(item):
        return "—" if item is None else str(item).replace("\r", " ").replace("\n", " ").replace("`", "\\`")

    score = data["score"]
    lines = [
        "# KB-Bench 提交报告", "",
        f"- {'执行' if id_field == 'evaluation_id' else '提交'} ID `{value(identity)}`",
        f"- 计划 ID `{value(data.get('plan_id'))}`",
        f"- 评分状态 `{value(result.get('scoring_status') or data.get('status'))}`",
        f"- 审核状态 `{value(data.get('review_status'))}`",
        f"- 分数 {value(score['overall'])}（通过 {value(score['passed'])}/{value(score['total'])}）",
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
    if not args.reason or not args.reason.strip():
        raise CliError(2, "REASON_REQUIRED", "审核需要 --reason")
    path = "/submissions/" + segment(args.submission_id)
    api = cli_api(args)
    assessment = args.assessment_set_id
    revision = args.review_revision
    if assessment is None and revision is None:
        submission = api.get(path)
        assessment = submission.get("assessment_set_id")
        revision = submission.get("review_revision")
    if not isinstance(assessment, str) or not assessment or type(revision) is not int or revision < 0:
        raise CliError(5, "MISSING_REVIEW_REVISION", "审核需要 assessment_set_id 与 review_revision")
    body = {"decision": args.decision, "reason": args.reason, "assessment_set_id": assessment,
            "review_revision": revision}
    if args.dry_run:
        return {"submission_id": args.submission_id, **body, "dry_run": True}
    return api.post(path + "/review", body, key=args.idempotency_key)


def command_doctor(args):

    api = cli_api(args)
    config = None
    config_error = None
    if args.config.is_file():
        try:
            config = _agent_config(args.config)
        except CliError as error:
            config_error = error.code
    target = {"config": str(args.config), "mode": "managed" if args.remote or args.profile == "certified" else "local"}
    gateway = _gateway_status()
    if config:
        target.update(model_id=config["model"].get("snapshot"), provider=config["model"].get("provider"),
                      adapter=config["harness"].get("adapter"))
        if target["mode"] == "local" and target["adapter"] == "pi-local":
            gateway = _gateway_status(config["harness"].get("pi_gateway_digest"))
    elif config_error:
        target["error_code"] = config_error
    else:
        target["error_code"] = "CONFIG_REQUIRED"
    gateway["model_id_configured"] = bool(target.get("model_id"))
    if gateway["model_id_configured"]:
        gateway["model_id"] = target["model_id"]
    harness = {"name": args.harness, "available": False, "version": None}
    try:
        harness.update(available=True, version=pi.pi_version())
    except CliError as error:
        harness["error_code"] = error.code
    diagnostics = {"api": api.base, "token_configured": bool(api.token), "token_source": args.token_source,
                   "reachable": False, "evaluation_api": False, "token_valid": None,
                   "harness": harness, "gateway": gateway, "evaluation_target": target,
                   "frozen_datasets": [], "recommended_profile": None}
    try:
        diagnostics["reachable"] = api.request("/healthz").get("ok") is True
        diagnostics["evaluation_api"] = api.evaluation_prefix + "/datasets" in api.request("/openapi.json").get("paths", {})
    except CliError as error:
        diagnostics["check_error"] = error.code
    if api.token and diagnostics["evaluation_api"]:
        try:
            api.get("/datasets?limit=1")
            diagnostics["token_valid"] = True
        except CliError as error:
            diagnostics["auth_check_error"] = error.code
            if error.code in {"INVALID_TOKEN", "AUTH_REQUIRED", "HTTP_401"}:
                diagnostics["token_valid"] = False
        else:
            try:
                page = api.get("/datasets?status=frozen&limit=5")
                diagnostics["frozen_datasets"] = [
                    {field: item[field] for field in ("dataset_id", "track", "version", "dataset_digest")
                     if field in item} for item in _items(page)
                ]
                diagnostics["frozen_datasets_truncated"] = bool(page.get("next_cursor"))
            except CliError as error:
                diagnostics["dataset_check_error"] = error.code
    if args.profile:
        mode = target["mode"]
        check = {"profile": args.profile, "execution_mode": mode, "ready": False}
        if gateway.get("endpoint_matches_config") is False:
            check["error_code"] = "MODEL_GATEWAY_MISMATCH"
        elif diagnostics["token_valid"] is True:
            probe = argparse.Namespace(config=args.config, dataset=args.dataset, profile=args.profile, filter="",
                                       baseline=None, tasks=False, idempotency_key=None)
            try:
                plan = _create_plan(api, probe, mode, dry_run=True, config=config)
                check.update(_plan_context(plan))
                check.update(plan.get("admission") or {"ready": True})
            except CliError as error:
                check["error_code"] = error.code
            except FileNotFoundError:
                check["error_code"] = "CONFIG_REQUIRED"
        else:
            check["error_code"] = diagnostics.get("auth_check_error", "AUTH_REQUIRED")
        diagnostics["profile_check"] = check
    return diagnostics


def command_request(args):
    parts = urlsplit(args.path)
    path = unquote(parts.path)
    if (not parts.path.startswith("/") or parts.scheme or parts.netloc or parts.fragment
            or "\\" in path or any(piece in {"", ".", ".."} for piece in path.split("/")[1:])):
        raise CliError(2, "INVALID_PATH", "请输入评测 API 资源路径，例如 /datasets")
    return cli_api(args).get(args.path)


def execute(args, action):
    try:
        result = action(args)
        emit(result, args.json, args.token, ascii_only=getattr(args, "ascii", False), pretty=args.pretty)
        return 0
    except CliError as error:
        failure = error
    except FileNotFoundError as failure:
        return _emit_error(args, CliError(4, "FILE_NOT_FOUND", "找不到请求的本地文件或目录",
                           details={"file": os.fsdecode(failure.filename)} if failure.filename else None))
    except (ValueError, TypeError, UnicodeError):
        failure = CliError(2, "INVALID_FORMAT", "输入文件或参数的格式无效")
    except OSError as error:
        failure = (CliError(5, "WINDOWS_EXECUTION_BLOCKED", "Windows 策略拦截了子进程")
                   if getattr(error, "winerror", None) == 4551 else
                   CliError(7, "IO_ERROR", "本地文件或网络传输无法完成", retryable=True))
    except Exception as error:
        failure = CliError(7, "INTERNAL_ERROR", "CLI 遇到未预期错误",
                           details={"error_type": type(error).__name__})
    return _emit_error(args, failure)


def _emit_error(args, error):
    emit(None, args.json, args.token, ascii_only=getattr(args, "ascii", False), pretty=args.pretty, error=error)
    return error.exit_code
