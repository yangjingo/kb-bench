"""KB-Bench command line entry point."""

from __future__ import annotations

import os
import sys
from importlib.metadata import version
from pathlib import Path

from harness.paths import load_env_file

from .commands import EXPERIMENTAL, MIGRATIONS, common, connection_args, execute, register, register_experimental, register_migrations
from .transport import CliError, Parser, emit


def _first_command(options):
    values = iter(options)
    for option in values:
        if option in {"--api", "--token"}:
            next(values, None)
        elif not option.startswith("-"):
            return option
    return None


def main(argv: list[str] | None = None) -> int:
    entry_point = argv is None
    argv = sys.argv[1:] if argv is None else argv
    options = argv[:argv.index("--")] if "--" in argv else argv
    as_json = True
    ascii_only = "--ascii" in options
    pretty = "--pretty" in options and "--json" not in options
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
        try:
            args = parser.parse_args(argv)
        except CliError:
            if not as_json:
                parser.print_usage(sys.stderr)
            raise
        args.json = as_json
        args.pretty = pretty
        args.explicit_json = "--json" in options
        if args.command in MIGRATIONS and (not experimental or args.command not in EXPERIMENTAL):
            print(f"kb-bench {args.command} 已并入 {MIGRATIONS[args.command]}。旧入口仅保留一个发布周期。", file=sys.stderr)
        if ((args.command == "submission" or args.command == "report")
                and args.format == "md" and not args.explicit_json):
            args.json = False
        connection_args(args)
        return execute(args, args.action)
    except CliError as error:
        failure = error
    except (OSError, UnicodeError, ValueError):
        failure = CliError(7, "CLI_STARTUP_FAILED", "CLI 初始化失败，请检查当前目录和 UTF-8 格式的 .env")
    except Exception as error:
        failure = CliError(7, "INTERNAL_ERROR", "CLI 遇到未预期错误",
                           details={"error_type": type(error).__name__})
    supplied_tokens = [option.partition("=")[2] for option in argv if option.startswith("--token=")]
    supplied_tokens.extend(value for flag, value in zip(argv, argv[1:])
                           if flag == "--token" and not value.startswith("-"))
    emit(None, as_json, os.environ.get("KB_API_TOKEN", ""), ascii_only=ascii_only, pretty=pretty, error=failure,
         extra_secrets=supplied_tokens)
    return failure.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
