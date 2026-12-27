"""RFC 0002 代码规模。python tests/perf/source_size.py [Git 版本]，默认统计工作区。"""

import argparse
import ast
import json
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GENERATED = {"evaluation.generated.ts", "chatcn-icons.tsx", "20261209_01_initialize_benchmark_tables.py"}


def effective(path, text):
    if path.suffix == ".py":
        docs = set()
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if ast.get_docstring(node) is not None:
                doc = node.body[0]
                docs.update(range(doc.lineno, doc.end_lineno + 1))
        return sum(i not in docs and bool(line.strip()) and not line.lstrip().startswith("#")
                   for i, line in enumerate(text.splitlines(), 1))
    if path.suffix == ".sh" or path.name.startswith("Dockerfile"):
        text = re.sub(r"(?m)^[ \t]*#.*$", "", text)
    if path.suffix in {".ts", ".tsx", ".css", ".html"}:
        pattern = r"<!--.*?-->|<!DOCTYPE[^>]*>" if path.suffix == ".html" else r"/\*.*?\*/"
        text = re.sub(pattern, lambda m: "\n" * m[0].count("\n"), text, flags=re.S)
    return sum(bool(line.strip()) and not line.lstrip().startswith("//") for line in text.splitlines())


def inventory(paths, read):
    stats = defaultdict(Counter)
    for path in map(Path, paths):
        if path.suffix not in {".py", ".ts", ".tsx", ".css", ".html", ".sh"} and not path.name.startswith("Dockerfile"):
            continue
        text = read(path.as_posix()).decode("utf-8-sig")
        group = "generated" if path.name in GENERATED else "tests" if "tests" in path.parts else "production"
        counts = dict(files=1, physical=len(text.splitlines()), effective=effective(path, text))
        stats[group].update(counts)
        if group == "production":
            stats[path.parts[1] if path.parts[0] in {"src", "website"} else path.parts[0]].update(counts)
    return dict(stats)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", nargs="?")
    revision = parser.parse_args().revision
    if revision:
        sha = git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()
        files = git("ls-tree", "-r", "-z", "--name-only", sha).decode().split("\0")
        stats = inventory(files, lambda path: git("show", f"{sha}:{path}"))
    else:
        files = git("ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0")
        stats = inventory({p for p in files if (ROOT / p).is_file()}, lambda path: (ROOT / path).read_bytes())
    print(json.dumps(stats, indent=2, sort_keys=True))
