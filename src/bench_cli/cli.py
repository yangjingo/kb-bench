"""KB-Bench command line entry point."""

import os
import sys
from importlib.metadata import version
from pathlib import Path

from harness.paths import load_env_file

from .commands import EXPERIMENTAL, MIGRATIONS, common, register, register_experimental, register_migrations
from .transport import CliError, Parser, emit


def _first_command(options):
    values = iter(options)
    for option in values:
        if option in {"--api", "--token"}:
            next(values, None)
        elif not option.startswith("-"):
            return option


def _startup_error():
    return CliError(7, "CLI_STARTUP_FAILED", "CLI 初始化失败，请检查当前目录和 UTF-8 格式的 .env")


def main(argv: list[str] | None = None) -> int:
    entry_point = argv is None
    argv = sys.argv[1:] if argv is None else argv
    options = argv[:argv.index("--")] if "--" in argv else argv
    ascii_only = "--ascii" in options
    explicit_json = "--json" in options
    args = None
    pretty = "--pretty" in options and not explicit_json
    try:
        if entry_point:
            for stream in (sys.stdout, sys.stderr):
                if hasattr(stream, "reconfigure"):
                    stream.reconfigure(encoding="utf-8")
        load_env_file(str(Path.cwd() / ".env"))
        parser = Parser(prog="kb-bench", description="发现冻结评测集、运行评测、提交证据并查看评分")
        common(parser, visible=True)
        parser.add_argument("--version", action="version", version=f"%(prog)s {version('kb-bench')}",
                            help="显示已安装的 CLI 版本")
        commands = parser.add_subparsers(dest="command", required=True, title="命令")
        selected = _first_command(options)
        experimental = "--experimental" in options
        if selected in EXPERIMENTAL or experimental and selected is None:
            register_experimental(commands)
        else:
            register(commands)
            if selected in MIGRATIONS:
                register_migrations(commands, selected)
        args = parser.parse_args(argv)
        args.json = not (getattr(args, "format", None) == "md" and not explicit_json)
        if args.command in MIGRATIONS and (not experimental or args.command not in EXPERIMENTAL):
            print(f"kb-bench {args.command} 已并入 {MIGRATIONS[args.command]}。旧入口仅保留一个发布周期。", file=sys.stderr)
        args.api = getattr(args, "api", os.environ.get("KB_SITE_API", ""))
        source = "flag" if hasattr(args, "token") else "env"
        args.token = getattr(args, "token", os.environ.get("KB_API_TOKEN", ""))
        args.token_source = source if args.token else "missing"
        emit(args.action(args), args.json, args.token, ascii_only=ascii_only, pretty=pretty)
        return 0
    except CliError as error:
        failure = error
    except FileNotFoundError as error:
        failure = (CliError(4, "FILE_NOT_FOUND", "找不到请求的本地文件或目录",
                            details={"file": os.fsdecode(error.filename)} if error.filename else None)
                   if args else _startup_error())
    except (ValueError, TypeError, UnicodeError):
        failure = CliError(2, "INVALID_FORMAT", "输入文件或参数的格式无效") if args else _startup_error()
    except OSError as error:
        failure = _startup_error()
        if args:
            failure = (CliError(5, "WINDOWS_EXECUTION_BLOCKED", "Windows 策略拦截了子进程")
                       if getattr(error, "winerror", None) == 4551 else
                       CliError(7, "IO_ERROR", "本地文件或网络传输无法完成", retryable=True))
    except Exception as error:
        failure = CliError(7, "INTERNAL_ERROR", "CLI 遇到未预期错误",
                           details={"error_type": type(error).__name__})
    supplied_tokens = [option.partition("=")[2] for option in argv if option.startswith("--token=")]
    supplied_tokens.extend(value for flag, value in zip(argv, argv[1:])
                           if flag == "--token" and not value.startswith("-"))
    emit(None, getattr(args, "json", True), getattr(args, "token", os.environ.get("KB_API_TOKEN", "")),
         ascii_only=ascii_only, pretty=pretty, error=failure, extra_secrets=supplied_tokens)
    return failure.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
