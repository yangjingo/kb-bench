"""Shared bounded subprocess execution for evaluation adapters."""

import os
import subprocess
import time
from dataclasses import dataclass
from tempfile import TemporaryFile

if __package__.startswith("src."):
    from src.kb_core.errors import BenchmarkError
else:
    from kb_core.errors import BenchmarkError


OUTPUT_LIMIT = 512 * 1024


@dataclass
class ProcessResult:
    stdout: bytes
    stderr: bytes
    returncode: int
    timed_out: bool


def run_process(argv, env, work, *, timeout, heartbeat=None, stdin_data=b"", pass_fds=(),
                stdout_limit=OUTPUT_LIMIT):
    deadline = time.monotonic() + timeout
    heartbeat_at = time.monotonic() + 2
    with TemporaryFile(dir=work) as stdin, TemporaryFile(dir=work) as stdout, TemporaryFile(dir=work) as stderr:
        stdin.write(stdin_data)
        stdin.seek(0)
        with subprocess.Popen(argv, cwd=work, env=env, stdin=stdin, stdout=stdout, stderr=stderr,
                              pass_fds=pass_fds) as process:
            timed_out = False
            try:
                while True:
                    now = time.monotonic()
                    if os.fstat(stdout.fileno()).st_size > stdout_limit or os.fstat(stderr.fileno()).st_size > OUTPUT_LIMIT:
                        raise BenchmarkError(8, "RUNNER_INVALID_OUTPUT", "运行器输出超过大小限制")
                    if now >= deadline:
                        timed_out = True
                        break
                    if heartbeat is not None and now >= heartbeat_at:
                        heartbeat()
                        heartbeat_at = now + 2
                    try:
                        process.wait(timeout=min(0.25, deadline - now))
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        if os.fstat(stdout.fileno()).st_size > stdout_limit or os.fstat(stderr.fileno()).st_size > OUTPUT_LIMIT:
            raise BenchmarkError(8, "RUNNER_INVALID_OUTPUT", "运行器输出超过大小限制")
        stdout.seek(0)
        stderr.seek(0)
        return ProcessResult(stdout.read(), stderr.read(), process.returncode, timed_out)
