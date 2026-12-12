"""The Pi and registered adapters share process execution without sharing their wire formats."""

import json
import os
import sys
import time

import pytest

from harness.pi import _answer
from harness.runner_io import OUTPUT_LIMIT, run_process
from harness.subprocess_runner import _run_one
from kb_core.errors import BenchmarkError


def test_pi_and_registered_runner_use_the_same_process_layer(tmp_path):
    pi = tmp_path / "fake_pi.py"
    pi.write_text(
        "import json, sys\n"
        "assert sys.argv[-1] == '题目？\\nA. 甲\\nB. 乙'\n"
        "for i in range(600): print(json.dumps({'type':'message_update','message':{'role':'assistant',"
        "'content':[{'type':'text','text':'x'*1024}]}}))\n"
        "print(json.dumps({'type':'message_end','message':{'role':'assistant',"
        "'content':[{'type':'text','text':'A'}], 'stopReason':'stop'}}))\n", encoding="utf-8")
    task = {"id": "q1", "question": "题目？", "format": "single", "options": {"A": "甲", "B": "乙"}}
    env = {**os.environ, "VERIFY_LM_API_KEY": "fixture"}
    row = _answer([sys.executable, str(pi)], task, "model", env, tmp_path, 10)
    assert row["output"] == {"answer": "A"}

    runner = tmp_path / "runner.py"
    runner.write_text("import json, sys\np=json.load(sys.stdin)\n"
                      "print(json.dumps({'output': {'answer': p['task']['id']}}))\n", encoding="utf-8")
    row = _run_one([sys.executable, str(runner)], env, tmp_path, {"task": task, "repeat_index": 1},
                   timeout=10, heartbeat=None)
    assert row["output"] == {"answer": "q1"}


def test_pi_final_answer_remains_bounded(tmp_path):
    pi = tmp_path / "large_pi.py"
    pi.write_text("import json\nprint(json.dumps({'type':'message_end','message':{'role':'assistant',"
                  f"'content':[{{'type':'text','text':'x'*{OUTPUT_LIMIT + 1}}}]}}}}))\n", encoding="utf8")
    with pytest.raises(BenchmarkError) as error:
        _answer([sys.executable, str(pi)], {"id": "t", "question": "Q", "format": "single"},
                "model", {"VERIFY_LM_API_KEY": "fixture"}, tmp_path, 10)
    assert error.value.code == "RUNNER_INVALID_OUTPUT"


def test_process_deadline_and_output_limit(tmp_path):
    started = time.monotonic()
    result = run_process([sys.executable, "-c", "import time; time.sleep(10)"], os.environ.copy(), tmp_path,
                         timeout=0.5)
    assert result.timed_out and time.monotonic() - started < 5
    with pytest.raises(BenchmarkError) as error:
        run_process([sys.executable, "-c", f"print('x' * {OUTPUT_LIMIT + 1})"], os.environ.copy(), tmp_path,
                    timeout=10)
    assert error.value.code == "RUNNER_INVALID_OUTPUT"
