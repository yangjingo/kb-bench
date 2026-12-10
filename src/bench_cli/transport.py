"""KB-Bench API transport and machine-readable outcomes."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ERROR_HINTS = {
    "AUTH_REQUIRED": "向评测服务管理员申请令牌，并设置 KB_API_TOKEN。",
    "INVALID_TOKEN": "检查 KB_API_TOKEN 是否属于当前 KB_SITE_API，必要时向管理员申请替换。",
    "INSUFFICIENT_SCOPE": "请管理员为当前操作授权。提交需要 submission:write，读取评分需要 eval:read，查看标准答案还需要 answers:read。",
    "SUBMISSION_TOKEN_LIMIT_REACHED": "该令牌的提交次数已用完。请向管理员申请新令牌，再用同一评测身份提交。",
    "DESTINATION_EXISTS": "为 --dir 或 --out-dir 指定一个新目录。",
    "INVALID_BUNDLE": "用 eval --bundle DIR 检查包含 manifest.json、config.json 和 results.jsonl 的证据目录。",
    "DATASET_NOT_QUERY_ONLY": "请从提供仅含作答输入的评测服务重新下载。",
    "INVALID_TRIALS": "按 details.issues 的行号修复 results.jsonl，再用 bundle 重新生成证据目录。",
    "INVALID_TRACE": "用 bundle --trace-template 查看格式，在客户端核对 Trace 的 Trial、轮次、attempt 及步骤时间。",
    "INVALID_PLAN": "用 eval --plan-file FILE 保存外部冻结计划。需要本地或托管执行时，用 eval --execute。",
    "PLAN_MISMATCH": "使用生成该证据束的计划 ID，或用正确的冻结计划重新生成。",
    "PLAN_NOT_FOUND": "核对计划 ID、服务地址和令牌身份。创建计划与提交证据须使用同一身份。",
    "PLAN_EXPIRED": "创建新计划，并按新计划重新准备答卷和证据束。",
    "SUBMISSION_NOT_FOUND": "核对提交 ID、服务地址和令牌对该提交的访问权限。",
    "FILE_DIGEST_MISMATCH": "查明文件是否变更或下载不完整。证据修改后用 bundle 重新生成清单。",
    "CONTENT_DIGEST_MISMATCH": "检查答卷是否变更。用原始作答记录重新构建证据束。",
    "IDEMPOTENCY_CONFLICT": "重试同一提交时使用原证据与原幂等键。新提交使用新键。",
    "UPLOAD_EXPIRED": "确认原提交是否已受理。未受理且计划仍有效时，用新幂等键重新提交。",
    "WAIT_TIMEOUT": "用 submission ID --wait 继续查询，ID 见 error.details。",
    "SCORING_FAILED": "记录 details.submission_id，请管理员核查评分任务。",
    "MODEL_ID_REQUIRED": "用 init-agent --model 指定本次获批的精确模型 ID。",
    "MODEL_GATEWAY_MISMATCH": "将 VERIFY_LM_BASE_URL 设置为本次 AgentConfig 中确认的 API 根地址，再运行 doctor。",
    "MODEL_GATEWAY_REQUIRED": "请在当前环境设置 VERIFY_LM_BASE_URL 和 VERIFY_LM_API_KEY。",
    "PI_NOT_FOUND": "安装 Pi CLI 并确保当前终端能运行 pi --version。",
    "PI_VERSION_FAILED": "检查当前终端能否运行 pi --version，再重试。",
    "WINDOWS_EXECUTION_BLOCKED": "本机策略阻止了运行器子进程启动。请联系终端管理员确认 Pi 或 Node.js 的执行权限。",
}


class CliError(Exception):
    def __init__(self, exit_code, code, message, *, retryable=False, details=None, model_observation=None, trace_steps=None):
        super().__init__(message)
        self.exit_code = exit_code
        self.code = code
        self.retryable = retryable
        self.details = details
        self.model_observation = model_observation
        self.trace_steps = trace_steps


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CliError(2, "INVALID_ARGUMENT", message)


def json_bytes(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def segment(value):
    if not isinstance(value, str) or not value or value in {".", ".."}:
        raise CliError(2, "INVALID_ARGUMENT", "资源 ID 不能为空或为路径段")
    return quote(value, safe="")


def query(path, **params):
    values = {key: value for key, value in params.items() if value not in (None, "")}
    return f"{path}?{urlencode(values)}" if values else path


def redact(value, secrets):
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[redacted]")
        return value
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, dict):
        secret_keys = {"token", "api_key", "access_token", "authorization", "password", "secret", "cookie", "x_api_token"}
        return {
            redact(key, secrets): redact(item, secrets)
            for key, item in value.items()
            if key.lower().replace("-", "_") not in secret_keys
        }
    return value


def emit(data, as_json, token="", *, ascii_only=False, pretty=False, error=None, extra_secrets=()):
    output = {"schema_version": "cli/v2", "ok": error is None}
    if error is None:
        output["data"] = data
    else:
        output["error"] = {"code": error.code, "message": str(error), "retryable": error.retryable}
        if hint := ERROR_HINTS.get(error.code):
            output["error"]["hint"] = hint
        if error.details is not None:
            output["error"]["details"] = error.details
    secrets = tuple(secret for secret in (token, os.environ.get("VERIFY_LM_API_KEY"), *extra_secrets)
                    if secret and secret.strip())
    output = redact(output, secrets)
    if as_json:
        print(json.dumps(output, ensure_ascii=ascii_only, allow_nan=False, indent=2 if pretty else None))
    elif error:
        print(f"{output['error']['code']}: {output['error']['message']}", file=sys.stderr)
        if "hint" in output["error"]:
            print(output["error"]["hint"], file=sys.stderr)
        if "details" in output["error"]:
            print(json.dumps(output["error"]["details"], ensure_ascii=False), file=sys.stderr)
    elif isinstance(data, str):
        print(output["data"], end="" if output["data"].endswith("\n") else "\n")
    else:
        print(json.dumps(output["data"], ensure_ascii=ascii_only, indent=2, allow_nan=False))


def _object(raw):
    try:
        value = json.loads(raw, parse_constant=_invalid_constant)
    except (ValueError, UnicodeError):
        raise CliError(7, "INVALID_RESPONSE", "服务未返回有效 JSON 对象") from None
    if not isinstance(value, dict):
        raise CliError(7, "INVALID_RESPONSE", "服务未返回有效 JSON 对象")
    return value


def _invalid_constant(value):
    raise ValueError(value)


def _http_error(error):
    status = error.code
    exit_code = {400: 2, 401: 3, 403: 3, 404: 4, 409: 5, 410: 4, 413: 2, 422: 2}.get(status, 7)
    retryable = status in (408, 429) or status >= 500
    retry_after = (error.headers.get("Retry-After", "") if error.headers else "").strip()
    try:
        response = _object(error.read(1024 * 1024))
    except CliError:
        response = {}
    finally:
        error.close()
    payload = response.get("error", response.get("detail"))
    details = payload.get("details") if isinstance(payload, dict) else None
    if retryable and retry_after.isascii() and retry_after.isdecimal() and len(retry_after) <= 10:
        reported = details if isinstance(details, dict) else {"response": details} if details is not None else {}
        details = {**reported, "retry_after_seconds": int(retry_after)}
    if isinstance(payload, dict):
        return CliError(
            exit_code, str(payload.get("code", f"HTTP_{status}")),
            str(payload.get("message", f"HTTP {status}")),
            retryable=payload.get("retryable", retryable) is True,
            details=details,
        )
    if status == 422 and isinstance(payload, list):
        issues = [
            {"field": ".".join(map(str, issue.get("loc", []))), "message": str(issue.get("msg", "无效值"))}
            for issue in payload[:50] if isinstance(issue, dict) and isinstance(issue.get("loc"), list)
        ]
        return CliError(2, "VALIDATION_FAILED", "服务拒绝了请求中的参数，请查看无效字段",
                        details={"issues": issues})
    return CliError(exit_code, f"HTTP_{status}", f"请求失败（HTTP {status}）", retryable=retryable, details=details)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def checked_url(url):
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise CliError(2, "INVALID_URL", "请输入有效的 HTTP(S) URL") from None
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.fragment or port == 0):
        raise CliError(2, "INVALID_URL", "请输入有效的 HTTP(S) URL，凭据通过独立选项传入")
    return parts


def open_http(url, method="GET", *, data=None, headers=None, timeout=30):
    checked_url(url)
    request = Request(url, method=method, data=data, headers=headers or {})
    try:
        return build_opener(_NoRedirect()).open(request, timeout=timeout)
    except HTTPError as error:
        raise _http_error(error) from None
    except (URLError, socket.timeout, ConnectionError, OSError):
        raise CliError(7, "SERVICE_UNAVAILABLE", "请求无法完成，请检查服务地址和网络", retryable=True) from None


class Api:
    evaluation_prefix = "/api/v2"

    def __init__(self, base, token="", timeout=30):
        if checked_url(base).query:
            raise CliError(2, "INVALID_URL", "--api 应为服务地址")
        self.base = base.rstrip("/")
        self.token = token
        self.timeout = timeout

    def request(self, path, *, body=None, timeout=None, key=None):
        headers = {"Accept": "application/json"}
        if self.token:
            headers["X-Api-Token"] = self.token
        method = "GET"
        data = None
        if body is not None:
            method = "POST"
            data = json_bytes(body)
            headers["Content-Type"] = "application/json"
            headers["Idempotency-Key"] = key or uuid.uuid4().hex
        with open_http(self.base + path, method, data=data, headers=headers, timeout=timeout or self.timeout) as response:
            if path.startswith(self.evaluation_prefix + "/") and response.headers.get_content_type() == "text/html":
                raise CliError(7, "EVALUATION_API_UNAVAILABLE", "服务未提供评测 API，请使用 kb-bench doctor 检查")
            return _object(response.read())

    def get(self, path, *, timeout=None):
        return self.request(self.evaluation_prefix + path, timeout=timeout)

    def post(self, path, body, *, key=None):
        return self.request(self.evaluation_prefix + path, body=body, key=key)
