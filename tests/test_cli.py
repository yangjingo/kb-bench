"""Exercise the CLI on its entry point and a loopback HTTP contract server."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from zipfile import ZipFile

from bench_cli.cli import main
from bench_cli.artifacts import answer_content_digest
from harness.evaluation import open_session
from harness.pi import _answer, endpoint_digest
from kb_core.bundle import ARTIFACT_MAX_BYTES, ARTIFACT_PATH, ARTIFACT_VERIFIER, task_prompt
from harness.runner_io import ProcessResult
from bench_cli.transport import CliError, _http_error
from bench_cli.commands import _read_result


REPO = Path(__file__).resolve().parents[1]
DEMO = REPO / "website/backend/seed_data/evalset_demo950.jsonl"
PLAN = "plan_001"
EVAL = "eval_001"
DIGEST = "d" * 64
TOKEN = "test-only-token"
CONFIG = """schema_version: agent_config/v2
model:
  name: example-model
  provider: internal
  snapshot: snapshot-1
harness:
  name: example-harness
  revision: 1.0.0
  adapter: external
"""


def file_entry(name, content):
    return {"path": name, "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def handle_request(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append((self.command, self.path, dict(self.headers), data))
        response = self.server.responses.get((self.command, self.path))
        status, result = response or (404, {"error": {"code": "NOT_FOUND", "message": "Missing fixture"}})
        if isinstance(result, bytes):
            body, mime = result, "application/octet-stream"
        else:
            body, mime = json.dumps(result).encode(), "application/json"
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = handle_request


class CliContract(unittest.TestCase):
    def test_entry_point_writes_utf8_when_redirected(self):
        result = subprocess.run([sys.executable, "-m", "bench_cli.cli", "--help"], check=True,
                                env={**os.environ, "PYTHONIOENCODING": "cp1252"}, capture_output=True, timeout=15)
        assert "发现冻结评测集" in result.stdout.decode("utf-8")

    def setUp(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.calls = []
        server.responses = {}
        self.server = server
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(server.shutdown)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.config = self.directory / "agent.yaml"
        self.config.write_text(CONFIG, encoding="utf-8")

    def run_cli(self, *args, site_api=None, check_stderr=True):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr), patch.dict(
            os.environ, {"KB_SITE_API": self.url if site_api is None else site_api, "KB_API_TOKEN": TOKEN}
        ):
            code = main(["--json", *args])
        self.diagnostics = stderr.getvalue()
        if check_stderr:
            self.assertEqual(self.diagnostics, "")
        return code, json.loads(stdout.getvalue())

    def respond(self, method, path, body, status=200):
        self.server.responses[method, path] = status, body

    def bundle(self, rows):
        root = self.directory / "bundle"
        root.mkdir()
        files = {
            "config.json": json.dumps({"plan_id": PLAN}).encode(),
            "results.jsonl": "".join(json.dumps(row) + "\n" for row in rows).encode(),
        }
        manifest = {
            "schema_version": "bundle/v2", "plan_id": PLAN, "dataset_digest": DIGEST,
            "files": [file_entry(name, content) for name, content in files.items()],
        }
        files["manifest.json"] = json.dumps(manifest).encode()
        for name, content in files.items():
            (root / name).write_bytes(content)
        return root

    def test_list_local_dataset_detail_without_network(self):
        status, info = self.run_cli("list", "--detail", str(DEMO))
        self.assertEqual(status, 0)
        self.assertEqual(info["data"]["stats"]["accepted"], 30)
        self.assertEqual(self.server.calls, [])

    def test_removed_retrieval_config_is_rejected_before_network_access(self):
        self.config.write_text(CONFIG + "  knowledge: [{retrieval: {backend: worker-local}}]\n", encoding="utf-8")
        status, result = self.run_cli("eval", "-c", str(self.config))
        self.assertEqual((status, result["error"]["code"]), (2, "RETRIEVAL_REMOVED"))
        self.assertEqual(self.server.calls, [])

    def test_default_dataset_and_dry_run_plan(self):
        self.respond("GET", "/api/v2/datasets?track=knowledge&status=frozen&limit=50",
                     {"items": [{"track": "knowledge", "status": "frozen", "version": "v1"}]})
        tasks = [{"id": "q1", "question": "测试题"}]
        self.respond("POST", "/api/v2/evaluations/plan", {"expected_trials": 5, "plan_id": "unexpected", "tasks": tasks})
        status, output = self.run_cli("eval", "-c", str(self.config))
        self.assertEqual(status, 0)
        self.assertEqual(output["data"], {"expected_trials": 5, "dataset": "knowledge@v1", "profile": "smoke"})
        request = json.loads(self.server.calls[-1][3])
        self.assertEqual(request["dataset"], "knowledge@v1")
        self.assertEqual(request["execution_mode"], "external")
        self.assertIs(request["dry_run"], True)

    def test_invalid_modes_and_legacy_commands_do_not_touch_network_or_write_plans(self):
        plan = self.directory / "plan.json"
        for args in [("eval", "--remote"), ("eval", "--local"), ("eval", "--baseline", EVAL),
                     ("eval", "--seed", "5"), ("eval", "--profile", "certified"),
                     ("eval", "--bundle", "unused", "--exec"), ("eval", "--plan-file", str(plan), "--execute"),
                     ("eval", "--execute"), ("doctor", "--remote"), ("--experimental", "list"),
                     ("init-agent",), ("request", "/datasets"), ("admin",), ("compare",), ("bundle", "report", "dir"),
                     ("plan",), ("run",), ("status",), ("results",), ("trace",), ("submit",), ("validate",), ("info",)]:
            with self.subTest(args=args):
                code, result = self.run_cli(*args)
                self.assertEqual(code, 2)
                self.assertIn(result["error"]["code"], ("INVALID_ARGUMENT", "EXTERNAL_ONLY"))
        self.assertEqual(self.server.calls, [])
        self.assertFalse(plan.exists())

    def test_external_regression_preview_has_no_gate_or_baseline(self):
        self.respond("POST", "/api/v2/evaluations/plan", {"expected_trials": 2, "repeat_count": 2})
        args = ("eval", "-c", str(self.config), "-d", "demo@v1", "--profile", "regression", "--repeat", "2")
        status, output = self.run_cli(*args)
        self.assertEqual((status, output["data"]["expected_trials"]), (0, 2))
        request = json.loads(self.server.calls[0][3])
        self.assertNotIn("baseline_evaluation_id", request)
        self.assertEqual(request["execution_mode"], "external")
        self.assertEqual(request["repeat_count"], 2)
        self.assertTrue(request["dry_run"])
        self.respond("POST", "/api/v2/evaluations/plan", {"repeat_count": 1})
        self.assertEqual(self.run_cli(*args)[1]["error"]["code"], "REPEAT_NOT_CONFIRMED")

    def test_freeze_rejects_missing_id_and_wrong_execution_mode_before_writing(self):
        destination = self.directory / "plan.json"
        args = ("eval", "-c", str(self.config), "-d", "demo@v1", "--plan-file", str(destination))
        for response in ({}, {"plan_id": PLAN, "execution_mode": "managed"}):
            self.respond("POST", "/api/v2/evaluations/plan", response)
            self.assertEqual(self.run_cli(*args)[1]["error"]["code"], "INVALID_RESPONSE")
            self.assertFalse(destination.exists())
        destination.write_text("keep me")
        self.assertEqual(self.run_cli(*args)[1]["error"]["code"], "DESTINATION_EXISTS")
        self.assertEqual(destination.read_text(), "keep me")
        self.assertEqual(len(self.server.calls), 2)

    def test_main_help_only_lists_the_stable_commands_and_shows_global_options_once(self):
        def help_text(*args):
            output = io.StringIO()
            with redirect_stdout(output), self.assertRaises(SystemExit) as exit_info:
                main([*args, "--help"])
            self.assertEqual(exit_info.exception.code, 0)
            return output.getvalue()

        root = help_text()
        self.assertIn("{doctor,list,download,eval,bundle,submission,leaderboard}", root)
        self.assertNotIn("{plan,", root)
        self.assertNotIn("--token", help_text("eval"))
        self.assertNotIn("--experimental", root)

    def test_list_returns_profile_combinations_from_catalog(self):
        self.respond("GET", "/api/v2/datasets?status=frozen&limit=50", {"items": [{
            "dataset_id": "demo@v1", "dataset_digest": DIGEST,
            "profiles": [{"profile": "full", "modes": ["external"]}],
        }], "next_cursor": None})
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["list", "--api", self.url, "--token", TOKEN, "--pretty"])
        self.assertEqual(code, 0)
        result = json.loads(output.getvalue())
        self.assertGreater(len(output.getvalue().splitlines()), 1)
        self.assertEqual(result["data"]["combinations"], [{
            "dataset": "demo@v1", "dataset_digest": DIGEST, "profile": "full", "modes": ["external"],
        }])
        self.respond("GET", "/api/v2/datasets/demo%40v1", {"dataset_id": "demo@v1", "dataset_digest": DIGEST})
        self.assertEqual(self.run_cli("list", "--detail", "demo@v1")[1]["data"]["dataset_digest"], DIGEST)

    def test_doctor_previews_external_config_without_invoking_a_runner(self):
        self.respond("GET", "/healthz", {"ok": True})
        self.respond("GET", "/openapi.json", {"paths": {"/api/v2/datasets": {}}})
        self.respond("GET", "/api/v2/datasets?limit=1", {"items": []})
        self.respond("GET", "/api/v2/datasets?status=frozen&limit=5", {"items": []})
        self.respond("POST", "/api/v2/evaluations/plan", {"expected_trials": 5})
        with patch("subprocess.run") as launch:
            status, result = self.run_cli("doctor", "-c", str(self.config), "-d", "demo@v1", "--profile", "smoke")
            launch.assert_not_called()
        self.assertEqual(status, 0)
        self.assertTrue(result["data"]["token_valid"])
        self.assertTrue(result["data"]["profile_check"]["ready"])
        self.assertNotIn("gateway", result["data"])
        request = json.loads(self.server.calls[-1][3])
        self.assertEqual(request["execution_mode"], "external")
        self.assertTrue(request["dry_run"])

    def test_json_flags_and_unexpected_errors(self):
        endpoint = "/api/v2/submissions/sub_1"
        self.respond("GET", endpoint, {"status": "scored", "display": "已评分"})
        for flags, expected in [(("--json",), "已评分"), (("--json", "--ascii"), r"\u5df2")]:
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                code = main(["submission", "sub_1", "--api", self.url, "--token", TOKEN, *flags])
            self.assertEqual(code, 0)
            self.assertIn(expected, stdout.getvalue())
            self.assertEqual(json.loads(stdout.getvalue())["data"]["display"], "已评分")
        with patch("bench_cli.commands.command_list", side_effect=RuntimeError("private value")):
            status, output = self.run_cli("list")
        self.assertEqual((status, output["error"]["code"]), (7, "INTERNAL_ERROR"))
        self.assertNotIn("private value", json.dumps(output))
        status, output = self.run_cli("list", "--", "--token=unparsed-secret")
        self.assertEqual((status, output["error"]["code"]), (2, "INVALID_ARGUMENT"))
        self.assertNotIn("unparsed-secret", json.dumps(output))
        status, output = self.run_cli("list", "--token=flag-secret", "flag-secret")
        self.assertEqual((status, output["error"]["code"]), (2, "INVALID_ARGUMENT"))
        self.assertNotIn("flag-secret", json.dumps(output))

    def test_pi_session_checks_frozen_gateway_before_launching(self):
        config = {
            "model": {"snapshot": "expected-model"},
            "harness": {"adapter": "pi-local", "pi_gateway_digest": endpoint_digest("https://approved.invalid/v1")},
        }
        plan = {"agent_config": config, "timeout_s": 10}
        environment = {"VERIFY_LM_BASE_URL": "https://other.invalid/v1", "VERIFY_LM_API_KEY": "fixture-key"}
        with patch.dict(os.environ, environment), patch("harness.pi._command") as launch:
            with self.assertRaises(CliError) as error, open_session(plan):
                self.fail("mismatched gateway may not start a runner")
        self.assertEqual(error.exception.code, "MODEL_GATEWAY_MISMATCH")
        launch.assert_not_called()

    def test_historical_evaluation_failed_only_keeps_summary(self):
        self.respond("GET", f"/api/v2/evaluations/{EVAL}/results?failed_only=true",
                     {"expected_trials": 30, "passed_trials": 29, "items": [{"pass": False}]})
        status, data = self.run_cli("submission", EVAL, "--failed-only")
        self.assertEqual(status, 0)
        self.assertEqual(data["data"]["expected_trials"], 30)

    def test_submission_wrong_answers_are_a_separate_authorized_query(self):
        self.respond("GET", "/api/v2/submissions/sub_1",
                     {"submission_id": "sub_1", "status": "scored", "assessment_set_id": "asmt_1"})
        base = "/api/v2/submissions/sub_1/assessments?assessment_set_id=asmt_1&failed_only=true"
        wrong = {"task_id": "q1", "repeat_index": 1, "pass": False, "reason_code": "WRONG_ANSWER"}
        self.respond("GET", base, {"items": [wrong]})
        self.respond("GET", base + "&show_answers=true", {"answers_included": True, "items": [
            {**wrong, "question": "Fixture query", "model_answer": "B", "standard_answer": "A"},
        ]})
        status, result = self.run_cli("submission", "sub_1", "--section", "score")
        self.assertEqual((status, result["data"]["wrong_tasks"]), (0, [wrong]))
        status, result = self.run_cli("submission", "sub_1", "--section", "score", "--show-answers")
        self.assertEqual((status, result["data"]["wrong_tasks"][0]["standard_answer"]), (0, "A"))
        status, result = self.run_cli("submission", "sub_1", "--section", "score", "--format", "md")
        self.assertEqual(status, 0)
        self.assertIn("WRONG_ANSWER", result["data"]["markdown"])
        self.assertNotIn("标准答案", result["data"]["markdown"])

    def test_content_digest_ignores_order_and_telemetry(self):
        first = {"task_id": "q1", "repeat_index": 1, "status": "completed", "output": {"answer": " A "}}
        second = {"task_id": "q2", "repeat_index": 1, "status": "timeout"}
        equivalent = {**first, "output": {"answer": "A"}, "metrics": {"latency_ms": 99}}
        self.assertEqual(answer_content_digest([first, second]), answer_content_digest([second, equivalent]))
        self.assertNotEqual(answer_content_digest([first, second]),
                            answer_content_digest([{**first, "repeat_index": 2}, second]))

    def test_pi_observation_records_upstream_metadata_without_echoing_credentials(self):
        task = {"id": "q1", "format": "short_answer", "question": "What is 2 + 2?"}
        token = "fixture-gateway-key"
        request_model = "fixture/rolling"
        message = {"role": "assistant", "model": request_model, "responseModel": "fixture/backend-17",
                   "responseId": "resp-17", "content": [{"type": "thinking", "thinking": "internal"},
                                                        {"type": "text", "text": '  {"answer":4}  '}],
                   "stopReason": "stop"}

        with patch("harness.pi.run_process") as launch:
            def observed_reply():
                event = json.dumps({"type": "message_end", "message": message}).encode()
                launch.return_value = ProcessResult(event, b"", 0, False)
                return _answer(["pi"], task, request_model, {"VERIFY_LM_API_KEY": token}, self.directory, 10,
                               capture_trace=True)

            reply = observed_reply()
            argv = launch.call_args.args[0]
            self.assertEqual(argv[-1], task["question"])
            self.assertFalse(any(arg in argv for arg in ("--no-tools", "--no-extensions", "--no-context-files")))
            records = reply["model_observation"]
            step, = reply["trace_steps"]
            self.assertEqual(step["inputs"]["messages"][0]["content"], launch.call_args.args[0][-1])
            self.assertEqual(step["outputs"]["messages"][0]["content"], '  {"answer":4}  ')
            self.assertNotIn("internal", json.dumps(step))
            self.assertEqual(records["requested_model"], request_model)
            self.assertEqual(records["response_model"], "fixture/backend-17")
            self.assertEqual(records["response_id"], "resp-17")
            self.assertEqual(records["source"], "pi_stream")
            self.assertTrue(records["started_at"].endswith("+00:00") and records["ended_at"].endswith("+00:00"))
            message.pop("responseModel")
            message.update(responseId=token, stopReason="error", errorMessage=f"test failure {token}")
            with self.assertRaises(CliError) as failed:
                observed_reply()
            observation = failed.exception.model_observation
            self.assertNotEqual(observation["invocation_id"], records["invocation_id"])
            self.assertIsNone(observation["response_model"])
            self.assertIsNone(observation["response_id"])
            self.assertNotIn(token, json.dumps(failed.exception.details))
            self.assertEqual(failed.exception.trace_steps[0]["status"], "error")

    def test_pi_prompt_contains_only_question_and_options(self):
        question = "原始题目？"
        for options in ({"A": "甲", "B": "乙"},
                        [{"label": "A", "text": "甲"}, {"label": "B", "text": "乙"}]):
            self.assertEqual(task_prompt({"question": question, "format": "single", "options": options}),
                             "原始题目？\nA. 甲\nB. 乙")
        self.assertEqual(task_prompt({"question": question, "format": "short_answer"}), question)

    def test_pi_rejects_plan_with_old_prompt_protocol(self):
        with self.assertRaises(CliError) as error:
            with open_session({"environment_protocol": "pi-process/1",
                               "agent_config": {"harness": {"adapter": "pi-local"}}}):
                pass
        self.assertEqual(error.exception.code, "RUNNER_CONFIGURATION_CHANGED")

    def test_bundle_trace_template_preserves_ordered_visible_inputs_and_outputs(self):
        template = self.directory / "client.jsonl"
        status, _ = self.run_cli("bundle", "--trace-template", str(template))
        self.assertEqual(status, 0)
        self.assertFalse(self.server.calls)
        trace = json.loads(template.read_bytes())
        trace["task_id"] = "q1"
        trace["steps"][0]["inputs"] = {"messages": [{"role": "user", "content": f"keep this prompt {TOKEN}"}]}
        trace["steps"][0]["outputs"] = {"content": "  exact response  ", "authorization": "discard this"}
        trace["steps"].append({**trace["steps"][0], "kind": "tool_call", "inputs": {"query": "q"},
                               "outputs": {"result": [1, 2]}})
        template.write_bytes(json.dumps(trace).encode())
        plan = self.directory / "plan.json"
        plan.write_bytes(json.dumps({"plan_id": PLAN, "dataset_digest": DIGEST, "agent_config": {},
                                     "expected_trials": 1}).encode())
        results = self.directory / "results.jsonl"
        results.write_bytes(b'{"task_id":"q1","repeat_index":1,"execution_attempt":1,"status":"failed"}\n')
        out = self.directory / "compiled"
        status, response = self.run_cli("bundle", str(results), "--plan", str(plan), "--out-dir", str(out),
                                        "--traces", str(template))
        self.assertEqual((status, response["data"]["trace_steps"]), (0, 2))
        recorded = json.loads((out / "traces/client.jsonl").read_bytes())
        self.assertEqual(recorded["steps"][0]["inputs"]["messages"][0]["content"], "keep this prompt [redacted]")
        self.assertEqual(recorded["steps"][0]["outputs"], {"content": "  exact response  "})
        self.assertEqual(recorded["steps"][1]["kind"], "tool_call")
        self.assertFalse(self.server.calls)
        trace["execution_attempt"] = 2
        template.write_bytes(json.dumps(trace).encode())
        invalid = self.directory / "invalid"
        status, response = self.run_cli("bundle", str(results), "--plan", str(plan), "--out-dir", str(invalid),
                                        "--traces", str(template))
        self.assertEqual((status, response["error"]["code"]), (2, "INVALID_TRACE"))
        self.assertFalse(invalid.exists())

    def test_wait_timeout_carries_evaluation_id(self):
        with patch("bench_cli.commands.time.monotonic", side_effect=[0, 3]):
            with self.assertRaises(CliError) as error:
                _read_result(None, EVAL, timeout=2, managed=True)
        self.assertEqual(error.exception.exit_code, 6)
        self.assertEqual(error.exception.details["evaluation_id"], EVAL)

    def test_machine_errors_hide_tokens(self):
        self.respond("GET", f"/api/v2/evaluations/{EVAL}/results", {
            "error": {"code": "FORBIDDEN", "message": f"Do not echo {TOKEN}", "details": {"token": TOKEN}},
        }, 403)
        status, result = self.run_cli("submission", EVAL)
        self.assertEqual(status, 3)
        self.assertEqual(result["error"]["code"], "FORBIDDEN")
        self.assertNotIn(TOKEN, json.dumps(result))

    def test_historical_trace_pagination(self):
        path = f"/api/v2/evaluations/{EVAL}/trials?task_id=q1&repeat_index=2"
        self.respond("GET", path + "&limit=50", {"items": [], "next_cursor": "page2"})
        self.respond("GET", path + "&cursor=page2&limit=50",
                     {"items": [{"trial_id": "tr_2", "task_id": "q1", "repeat_index": 2}]})
        self.respond("GET", "/api/v2/trials/tr_2/trace", {"trace_id": "trace-1"})
        status, result = self.run_cli("submission", EVAL, "--section", "trace", "--task", "q1", "--repeat-index", "2")
        self.assertEqual((status, result["data"]["trace_id"]), (0, "trace-1"))

    def test_leaderboard_sends_filters_only_for_entry_queries(self):
        self.respond("GET", "/api/v2/leaderboards/board_1/entries?limit=50&verified_only=true"
                     "&max_p95_ms=250&cost_currency=CNY&max_total_cost=0.25", {"items": []})
        status, result = self.run_cli("leaderboard", "--board", "board_1", "--verified-only", "--max-p95-ms", "250",
                                      "--cost-currency", "cny", "--max-total-cost", "0.25")
        self.assertEqual((status, result["data"]["items"]), (0, []))
        self.assertEqual(self.run_cli("leaderboard", "--board", "board_1", "--max-total-cost", "1")[0], 2)
        self.assertEqual(self.run_cli("leaderboard", "--dataset", "demo950", "--profile", "full", "--verified-only")[0], 2)
        groups_path = "/api/v2/leaderboards?dataset=demo950%40demo950&profile=full&limit=50"
        self.respond("GET", groups_path,
                     {"items": [{"board_id": "board_1"}], "next_cursor": None})
        self.respond("GET", "/api/v2/leaderboards/board_1/entries?limit=3", {"items": [{"rank": 1}]})
        status, result = self.run_cli("leaderboard", "--dataset", "demo950@demo950", "--profile", "full", "--top", "3")
        self.assertEqual((status, result["data"]["items"]), (0, [{"rank": 1}]))
        self.respond("GET", groups_path, {"items": [{"board_id": "board_1"}, {"board_id": "board_2"}]})
        self.respond("GET", "/api/v2/leaderboards/board_2/entries?limit=3", {"items": [{"rank": 1, "model": "second"}]})
        status, result = self.run_cli("leaderboard", "--dataset", "demo950@demo950", "--profile", "full", "--top", "3")
        self.assertEqual(status, 0)
        self.assertEqual(result["data"]["items"][1]["entries"], [{"rank": 1, "model": "second"}])

    def test_retry_after_is_available_to_scripts_and_respected_while_waiting(self):
        headers = Message()
        headers["Retry-After"] = "7"
        response = HTTPError("http://localhost", 429, "busy", headers,
                             io.BytesIO(b'{"error":{"code":"EVALUATION_QUEUE_FULL","retryable":true}}'))
        error = _http_error(response)
        self.assertEqual((error.exit_code, error.code, error.retryable), (7, "EVALUATION_QUEUE_FULL", True))
        self.assertEqual(error.details, {"retry_after_seconds": 7})

        class WaitAPI:
            timeout = 20
            busy = True

            def get(self, _path, *, timeout):
                if self.busy:
                    self.busy = False
                    raise error
                return {"status": "scored"}

        with patch("bench_cli.commands.time.sleep") as sleep:
            self.assertEqual(_read_result(WaitAPI(), "sub_1", timeout=20)["status"], "scored")
        sleep.assert_called_once_with(7)

    def test_bundle_dry_run_and_duplicate_trial_diagnostic(self):
        row = {"task_id": "q1", "repeat_index": 1, "execution_attempt": 1,
               "status": "completed", "output": {"answer": "B"}}
        root = self.bundle([row])
        status, output = self.run_cli("eval", "--bundle", str(root))
        self.assertEqual(status, 0)
        self.assertEqual(output["data"]["trials"], 1)
        self.assertEqual(self.server.calls, [])
        results = root / "results.jsonl"
        results.write_bytes(results.read_bytes() * 2)
        manifest = root / "manifest.json"
        data = json.loads(manifest.read_bytes())
        data["files"][1] = file_entry("results.jsonl", results.read_bytes())
        manifest.write_bytes(json.dumps(data).encode())
        status, output = self.run_cli("eval", "--bundle", str(root))
        self.assertEqual(status, 2)
        self.assertEqual(output["error"]["details"]["issues"], [{"line": 2, "code": "DUPLICATE_TRIAL"}])

    def test_prepare_external_bundle_from_plan_output(self):
        plan = self.directory / "plan.json"
        config = {"model": {"name": "example"}, "harness": {"name": "example"}}
        self.respond("POST", "/api/v2/evaluations/plan", {
            "plan_id": PLAN, "dataset_digest": DIGEST, "expected_trials": 1, "agent_config": config,
            "tasks": [{"id": "q1", "question": "题面"}],
        }, 201)
        status, frozen = self.run_cli("eval", "-c", str(self.config), "-d", "knowledge@v1", "--plan-file", str(plan))
        self.assertEqual((status, frozen["data"]["plan_id"]), (0, PLAN))
        self.assertNotIn("tasks", frozen["data"])
        self.assertEqual(json.loads(plan.read_bytes())["tasks"][0]["id"], "q1")
        self.assertEqual(json.loads(self.server.calls[0][3])["execution_mode"], "external")
        results = self.directory / "results.jsonl"
        results.write_bytes(b'{"task_id":"q1","repeat_index":1,"execution_attempt":1,"status":"failed"}\n')
        root = self.directory / "bundle"
        args = ("bundle", str(results), "--plan", str(plan), "--out-dir", str(root))
        status, output = self.run_cli(*args)
        self.assertEqual((status, output["data"]["trials"], output["data"]["expected_trials"]), (0, 1, 1))
        self.assertEqual(json.loads((root / "config.json").read_bytes()), {"plan_id": PLAN, "agent_config": config})
        self.assertEqual(self.run_cli("eval", "--bundle", str(root))[0], 0)
        self.assertEqual(self.run_cli(*args)[1]["error"]["code"], "DESTINATION_EXISTS")
        self.assertEqual(len(self.server.calls), 1)

    def test_artifact_bundle_records_exact_delivery_and_rejects_managed_plan(self):
        plan = self.directory / "plan.json"
        delivery = self.directory / "reconciliation.json"
        delivery.write_bytes(b'{"items": []}')
        root = self.directory / "bundle"
        args = ("bundle", str(delivery), "--plan", str(plan), "--out-dir", str(root))
        record = {"plan_id": PLAN, "dataset_digest": DIGEST, "agent_config": {}, "expected_trials": 1,
                  "tasks": [{"id": "q1"}], "submission_kind": "artifact", "profile": "full",
                  "artifact": {"version": ARTIFACT_VERIFIER, "path": ARTIFACT_PATH, "max_bytes": ARTIFACT_MAX_BYTES}}
        plan.write_bytes(json.dumps({**record, "execution_mode": "managed"}).encode())
        self.assertEqual(self.run_cli(*args)[1]["error"]["code"], "EXTERNAL_ONLY")
        self.assertFalse(root.exists())
        plan.write_bytes(json.dumps({**record, "execution_mode": "external"}).encode())
        self.assertEqual(self.run_cli(*args)[0], 0)
        self.assertEqual((root / ARTIFACT_PATH).read_bytes(), delivery.read_bytes())
        row = json.loads((root / "results.jsonl").read_bytes())
        self.assertEqual(row["output"]["answer"], {
            "path": ARTIFACT_PATH, "sha256": hashlib.sha256(delivery.read_bytes()).hexdigest(),
        })
        self.assertTrue(self.run_cli("eval", "--bundle", str(root))[1]["data"]["valid"])
        self.assertFalse(self.server.calls)

    def test_submission_wait_reports_scoring_failure(self):
        path = "/api/v2/submissions/sub_1"
        self.respond("GET", path, {"submission_id": "sub_1", "status": "scoring"})
        self.assertEqual(self.run_cli("submission", "sub_1")[1]["data"]["status"], "scoring")
        self.respond("GET", path, {"submission_id": "sub_1", "status": "scored", "review_status": "pending"})
        status, output = self.run_cli("submission", "sub_1", "--wait")
        self.assertEqual((status, output["data"]["status"], output["data"]["review_status"]), (0, "scored", "pending"))
        self.respond("GET", path, {"submission_id": "sub_1", "status": "failed"})
        status, output = self.run_cli("submission", "sub_1", "--wait")
        self.assertEqual((status, output["error"]["code"]), (8, "SCORING_FAILED"))
        self.assertEqual(output["error"]["details"]["submission_id"], "sub_1")

    def test_doctor_checks_configured_token_and_auth_error_has_hint(self):
        self.respond("GET", "/healthz", {"ok": True})
        self.respond("GET", "/openapi.json", {"paths": {"/api/v2/datasets": {}}})
        self.respond("GET", "/api/v2/datasets?limit=1",
                     {"detail": {"code": "INVALID_TOKEN", "message": "无效令牌"}}, 401)
        self.respond("GET", "/api/v2/datasets?status=frozen&limit=1",
                     {"detail": {"code": "INVALID_TOKEN", "message": "无效令牌"}}, 401)
        status, output = self.run_cli("doctor")
        self.assertEqual(status, 0)
        self.assertTrue(output["data"]["evaluation_api"])
        self.assertFalse(output["data"]["token_valid"])
        self.assertEqual(output["data"]["auth_check_error"], "INVALID_TOKEN")
        status, output = self.run_cli("list", "--limit", "1")
        self.assertEqual((status, output["error"]["code"]), (3, "INVALID_TOKEN"))
        self.assertIn("KB_API_TOKEN", output["error"]["hint"])

    def test_api_validation_reports_fields_without_echoing_inputs(self):
        self.respond("GET", "/api/v2/datasets?status=frozen&limit=50", {"detail": [
            {"loc": ["query", "limit"], "msg": "Invalid limit", "input": "private probe"}
        ]}, 422)
        status, output = self.run_cli("list")
        self.assertEqual((status, output["error"]["code"]), (2, "VALIDATION_FAILED"))
        self.assertEqual(output["error"]["details"]["issues"], [{"field": "query.limit", "message": "Invalid limit"}])

    def test_submission_upload_uses_no_site_token_and_retry_is_stable(self):
        row = {"task_id": "q1", "repeat_index": 1, "execution_attempt": 1,
               "status": "completed", "output": {"answer": "B"}}
        root = self.bundle([row])
        self.respond("POST", "/api/v2/submission-uploads", {"upload_id": "upload_1", "upload_url": self.url + "/store"}, 201)
        self.respond("PUT", "/store", b"", 200)
        self.respond("POST", "/api/v2/submissions/validate", {"valid": True})
        self.respond("POST", "/api/v2/submissions", {"submission_id": "sub_1", "status": "scored", "summary": {"total": 1}})
        args = ("eval", "--bundle", str(root), "--execute", "--idempotency-key", "submit-key")
        status, result = self.run_cli(*args)
        self.assertEqual((status, result["data"]["submission_id"]), (0, "sub_1"))
        status, result = self.run_cli(*args, "--api", self.url, site_api="http://127.0.0.1:0")
        self.assertEqual((status, result["data"]["submission_id"]), (0, "sub_1"))
        first, upload, validation, submit, again, uploaded_again, *_ = self.server.calls
        self.assertEqual(first[2]["Idempotency-Key"], "submit-key:upload")
        self.assertEqual(first[3], again[3])
        self.assertEqual(upload[3], uploaded_again[3])
        self.assertNotIn("X-Api-Token", upload[2])
        self.assertEqual(validation[2]["Idempotency-Key"], "submit-key:validate")
        self.assertEqual(submit[2]["Idempotency-Key"], "submit-key")
        with ZipFile(io.BytesIO(upload[3])) as archive:
            self.assertEqual(set(archive.namelist()), {"manifest.json", "config.json", "results.jsonl"})
        self.respond("POST", "/api/v2/submissions", {"error": {
            "code": "SUBMISSION_TOKEN_LIMIT_REACHED", "message": "quota exhausted", "retryable": False,
        }}, 403)
        status, result = self.run_cli("eval", "--bundle", str(root), "--execute", "--idempotency-key", "new-submit")
        self.assertEqual((status, result["error"]["code"], result["error"]["retryable"]),
                         (3, "SUBMISSION_TOKEN_LIMIT_REACHED", False))
        self.assertIn("申请新令牌", result["error"]["hint"])

        self.respond("POST", "/api/v2/submissions", {"submission_id": "sub_1", "status": "pending"}, 202)
        self.respond("GET", "/api/v2/submissions/sub_1", {"status": "scored", "review_status": "pending"})
        self.server.calls.clear()
        args = ("eval", "--bundle", str(root), "--execute")
        for _ in range(2):
            status, result = self.run_cli(*args)
            self.assertEqual((status, result["data"]["review_status"]), (0, "pending"))
        keys = [headers["Idempotency-Key"] for method, path, headers, _ in self.server.calls
                if method == "POST" and path == "/api/v2/submissions"]
        self.assertTrue(keys[0].startswith("bundle-"))
        self.assertEqual(keys[0], keys[1])

    def test_download_verifies_before_publish(self):
        snapshot = b'{"id":"q1"}\n'
        manifest = {"files": [file_entry("evalset.jsonl", snapshot)]}
        dest = self.directory / "snapshot"
        self.respond("GET", "/api/v2/datasets/knowledge%40v1/manifest",
                     {"manifest": manifest, "download_urls": {"evalset.jsonl": self.url + "/snapshot"}})
        self.respond("GET", "/snapshot", b"tampered")
        args = ("download", "-d", "knowledge@v1", "--dir", str(dest))
        self.assertEqual(self.run_cli(*args)[0], 5)
        self.assertFalse(dest.exists())
        self.respond("GET", "/snapshot", snapshot)
        self.assertEqual(self.run_cli(*args)[0], 0)
        self.assertEqual((dest / "evalset.jsonl").read_bytes(), snapshot)
        self.assertNotIn("X-Api-Token", self.server.calls[-1][2])

    def test_download_rejects_a_snapshot_with_golden_answers(self):
        path = "/api/v2/datasets/knowledge%40v1/manifest"
        dest = self.directory / "snapshot"
        snapshot = b'{"id":"q1","question":"Fixture","golden":{"answer":"fixture"}}\n'
        query = {"manifest": {"files": [file_entry("evalset.jsonl", snapshot)]},
                 "download_urls": {"evalset.jsonl": self.url + "/snapshot"}}
        self.respond("GET", path, query)
        self.respond("GET", "/snapshot", snapshot)
        args = ("download", "-d", "knowledge@v1", "--dir", str(dest))
        status, response = self.run_cli(*args)
        self.assertEqual((status, response["error"]["code"]), (5, "DATASET_NOT_QUERY_ONLY"))
        self.assertFalse(dest.exists())
        query["manifest"]["files"].append(file_entry("answers.jsonl", snapshot))
        self.respond("GET", path, query)
        status, response = self.run_cli(*args)
        self.assertEqual((status, response["error"]["code"]), (5, "DATASET_NOT_QUERY_ONLY"))
        self.assertFalse(dest.exists())


if __name__ == "__main__":
    unittest.main()
