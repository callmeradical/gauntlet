"""human-review-gate: optional .gauntlet.json review config and fail-closed review_check."""

import http.server
import json
import os
import subprocess
import sys
import threading
import unittest

import helpers


class StubFactoryFloor:
    """Minimal local HTTP stub serving /api/v1/reviews."""

    def __init__(self, handler_fn):
        self.handler_fn = handler_fn
        self.requests = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append(self.path)
                code, body = outer.handler_fn(self.path)
                raw = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class ReviewGateTest(unittest.TestCase):
    def setUp(self):
        self._home = helpers.fake_home()
        self.home = self._home.__enter__()
        self.addCleanup(self._home.__exit__, None, None, None)
        self.server = helpers.load_server()

    def make_project(self, review_cfg=None, tasks=None):
        cfg = {"integration_branch": "main"}
        if review_cfg is not None:
            cfg["review"] = review_cfg
        repo = helpers.make_repo(self.home, "proj-%d" % len(os.listdir(self.home)), config=cfg)
        loop = "loop-%d" % len(os.listdir(self.home))
        self.server.loop_start(loop=loop, repo=repo, change="ch")
        self.server.loop_update(loop=loop, slice="auth", status="pass")
        if tasks:
            self.server.task_plan(loop=loop, slice="auth", tasks=tasks)
        return repo, loop

    def test_config_validation_for_review_block(self):
        repo_bad = helpers.make_repo(self.home, "bad-gate", config={"integration_branch": "main", "review": {"gate": "always"}})
        with self.assertRaises(self.server.GauntletError) as ctx:
            self.server.config_read(repo=repo_bad)
        self.assertEqual(ctx.exception.code, "config_invalid")
        self.assertIn("review.gate", ctx.exception.details["fields"])

        repo_bad_url = helpers.make_repo(
            self.home, "bad-url", config={"integration_branch": "main", "review": {"factoryfloor_url": "ftp://localhost"}}
        )
        with self.assertRaises(self.server.GauntletError) as ctx:
            self.server.config_read(repo=repo_bad_url)
        self.assertIn("review.factoryfloor_url", ctx.exception.details["fields"])

    def test_gate_none_skips_http_call(self):
        _, loop = self.make_project(review_cfg={"gate": "none", "factoryfloor_url": "http://127.0.0.1:1"})
        res = self.server.review_check(loop=loop, slice="auth")
        self.assertEqual(res["gate"], "none")
        self.assertTrue(res["allowed"])
        self.assertEqual(res["status"], "skipped")

    def test_gate_human_allows_when_all_tasks_approved_and_fresh(self):
        stub = StubFactoryFloor(
            lambda path: (
                200,
                {
                    "status": "approved",
                    "tasks": {
                        "t1": {"decision": "approved", "stale": False, "note": ""},
                        "t2": {"decision": "approved", "stale": False, "note": "looks good"},
                    },
                },
            )
        )
        self.addCleanup(stub.close)
        _, loop = self.make_project(
            review_cfg={"gate": "human", "factoryfloor_url": stub.url},
            tasks=[{"id": "t1", "title": "One"}, {"id": "t2", "title": "Two"}],
        )
        res = self.server.review_check(loop=loop, slice="auth")
        self.assertTrue(res["allowed"])
        self.assertEqual(res["status"], "approved")
        self.assertEqual(res["blocking"], [])

    def test_gate_human_blocks_on_changes_requested_stale_and_omitted(self):
        stub = StubFactoryFloor(
            lambda path: (
                200,
                {
                    "status": "changes_requested",
                    "tasks": {
                        "t1": {"decision": "approved", "stale": True, "note": ""},
                        "t2": {"decision": "changes_requested", "stale": False, "note": "handle nil error"},
                    },
                },
            )
        )
        self.addCleanup(stub.close)
        _, loop = self.make_project(
            review_cfg={"gate": "human", "factoryfloor_url": stub.url},
            tasks=[{"id": "t1", "title": "One"}, {"id": "t2", "title": "Two"}, {"id": "t3", "title": "Three"}],
        )
        res = self.server.review_check(loop=loop, slice="auth")
        self.assertFalse(res["allowed"])
        self.assertEqual(res["status"], "changes_requested")
        by_task = {b["task"]: b for b in res["blocking"]}
        self.assertTrue(by_task["t1"]["stale"])
        self.assertEqual(by_task["t2"]["note"], "handle nil error")
        self.assertEqual(by_task["t3"]["decision"], "pending")

    def test_gate_human_returns_pending_for_pending_stale_and_omitted_without_change_request(self):
        cases = (
            (
                "explicit_pending",
                {"status": "pending", "tasks": {"t1": {"decision": "pending", "stale": False, "note": ""}}},
            ),
            (
                "stale_approved_only",
                {"status": "approved", "tasks": {"t1": {"decision": "approved", "stale": True, "note": ""}}},
            ),
            (
                "omitted_task_with_approved_top_level",
                {"status": "approved", "tasks": {}},
            ),
            (
                "stale_changes_requested_becomes_pending",
                {"status": "pending", "tasks": {"t1": {"decision": "changes_requested", "stale": True, "note": "old"}}},
            ),
        )
        for label, payload in cases:
            stub = StubFactoryFloor(lambda _p, body=payload: (200, body))
            self.addCleanup(stub.close)
            _, loop = self.make_project(
                review_cfg={"gate": "human", "factoryfloor_url": stub.url},
                tasks=[{"id": "t1", "title": "One"}],
            )
            with self.subTest(case=label):
                res = self.server.review_check(loop=loop, slice="auth")
                self.assertFalse(res["allowed"])
                self.assertEqual(res["status"], "pending")
                self.assertEqual(len(res["blocking"]), 1)
                self.assertEqual(res["blocking"][0]["task"], "t1")

    def test_gate_human_changes_requested_precedence_overrides_pending_top_level(self):
        stub = StubFactoryFloor(
            lambda _p: (
                200,
                {
                    "status": "pending",
                    "tasks": {
                        "t1": {"decision": "pending", "stale": False, "note": ""},
                        "t2": {"decision": "changes_requested", "stale": False, "note": "fix race"},
                    },
                },
            )
        )
        self.addCleanup(stub.close)
        _, loop = self.make_project(
            review_cfg={"gate": "human", "factoryfloor_url": stub.url},
            tasks=[{"id": "t1", "title": "One"}, {"id": "t2", "title": "Two"}],
        )
        res = self.server.review_check(loop=loop, slice="auth")
        self.assertFalse(res["allowed"])
        self.assertEqual(res["status"], "changes_requested")
        self.assertEqual({b["task"] for b in res["blocking"]}, {"t1", "t2"})

    def test_gate_human_legacy_taskless_slice_checks_slice_unit(self):
        stub = StubFactoryFloor(
            lambda path: (200, {"status": "approved", "tasks": {"slice": {"decision": "approved", "stale": False, "note": ""}}})
        )
        self.addCleanup(stub.close)
        _, loop = self.make_project(review_cfg={"gate": "human", "factoryfloor_url": stub.url}, tasks=None)
        res = self.server.review_check(loop=loop, slice="auth")
        self.assertTrue(res["allowed"])
        self.assertEqual(res["status"], "approved")

    def test_gate_human_fails_closed_on_unreachable_non200_and_malformed_json(self):
        # Unreachable
        _, loop1 = self.make_project(review_cfg={"gate": "human", "factoryfloor_url": "http://127.0.0.1:1"})
        with self.assertRaises(self.server.GauntletError) as ctx:
            self.server.review_check(loop=loop1, slice="auth")
        self.assertEqual(ctx.exception.code, "review_unavailable")

        # Non-200 and malformed shapes
        for code, payload in ((500, {"error": "boom"}), (200, "{}"), (200, "[]"), (200, "not-json"), (200, {"status": "approved", "tasks": {"t1": {"decision": "approved"}}})):
            stub = StubFactoryFloor(lambda _p, c=code, body=payload: (c, body))
            self.addCleanup(stub.close)
            _, loop = self.make_project(
                review_cfg={"gate": "human", "factoryfloor_url": stub.url},
                tasks=[{"id": "t1", "title": "One"}],
            )
            with self.subTest(code=code, payload=payload):
                with self.assertRaises(self.server.GauntletError) as ctx:
                    self.server.review_check(loop=loop, slice="auth")
                self.assertEqual(ctx.exception.code, "review_unavailable")

    def test_cli_review_check(self):
        stub = StubFactoryFloor(
            lambda path: (200, {"status": "approved", "tasks": {"t1": {"decision": "approved", "stale": False, "note": ""}}})
        )
        self.addCleanup(stub.close)
        _, loop = self.make_project(
            review_cfg={"gate": "human", "factoryfloor_url": stub.url},
            tasks=[{"id": "t1", "title": "One"}],
        )
        proc = subprocess.run(
            [sys.executable, helpers.SERVER, "review", "check", loop, "auth"],
            env=dict(os.environ, HOME=self.home),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["allowed"])


if __name__ == "__main__":
    unittest.main()
