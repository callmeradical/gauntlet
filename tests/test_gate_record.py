"""pre-build-plan-and-gate: durable gate_record MCP/CLI tool under state_dir/gates/."""

import json
import os
import subprocess
import sys
import unittest

import helpers


class GateRecordTest(unittest.TestCase):
    def setUp(self):
        self._home = helpers.fake_home()
        self.home = self._home.__enter__()
        self.addCleanup(self._home.__exit__, None, None, None)
        self.server = helpers.load_server()
        self.repo = helpers.make_repo(self.home, "factoryfloor", config={"integration_branch": "master"})
        self.state_dir = os.path.join(self.home, ".local", "state", "gauntlet")

    def test_record_pass_verdict_atomically_without_polluting_top_level_loops(self):
        res = self.server.gate_record(
            repo=self.repo,
            change="workflow-map",
            verdict="PASS",
            prd="docs/prd/002-workflow-map.md",
        )
        self.assertEqual(res["schema"], 1)
        self.assertEqual(res["project"], "factoryfloor")
        self.assertEqual(res["repo"], self.repo)
        self.assertEqual(res["change"], "workflow-map")
        self.assertEqual(res["verdict"], "PASS")
        self.assertIsNone(res["gap"])
        self.assertTrue(os.path.isfile(res["path"]))
        self.assertEqual(os.path.basename(res["path"]), "factoryfloor--workflow-map.json")

        # Top-level state_dir has only gates/ (no stray .json loop files), status() stays clean
        self.assertEqual(os.listdir(self.state_dir), ["gates"])
        self.assertEqual(self.server.status(), {"loops": []})

    def test_record_hold_preserves_verbatim_gap_and_rejects_missing_gap(self):
        with self.assertRaises(self.server.GauntletError) as ctx:
            self.server.gate_record(repo=self.repo, change="workflow-map", verdict="HOLD")
        self.assertEqual(ctx.exception.code, "invalid_gate")

        with self.assertRaises(self.server.GauntletError) as ctx:
            self.server.gate_record(repo=self.repo, change="workflow-map", verdict="HOLD", gap="   ")
        self.assertEqual(ctx.exception.code, "invalid_gate")

        gap_text = "Lens 1 — Comprehension\nMissing schema for /api/v1/workflow"
        res = self.server.gate_record(repo=self.repo, change="workflow-map", verdict="HOLD", gap=gap_text)
        self.assertEqual(res["verdict"], "HOLD")
        self.assertEqual(res["gap"], gap_text)
        with open(res["path"], encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk["gap"], gap_text)

    def test_reject_invalid_change_and_invalid_verdict(self):
        for bad_change in ("../escape", "a/b", "", "BAD_UPPER"):
            with self.subTest(change=bad_change):
                with self.assertRaises(self.server.GauntletError) as ctx:
                    self.server.gate_record(repo=self.repo, change=bad_change, verdict="PASS")
                self.assertEqual(ctx.exception.code, "invalid_id")
                self.assertEqual(ctx.exception.details["kind"], "change")

        with self.assertRaises(self.server.GauntletError) as ctx:
            self.server.gate_record(repo=self.repo, change="ok-change", verdict="MAYBE")
        self.assertEqual(ctx.exception.code, "invalid_status")

    def test_cli_and_mcp_gate_record(self):
        proc = subprocess.run(
            [sys.executable, helpers.SERVER, "gate", "record", self.repo, "cli-ch", "PASS", "--prd", "docs/prd/001.md"],
            env=dict(os.environ, HOME=self.home),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["verdict"], "PASS")
        self.assertEqual(data["change"], "cli-ch")

        client = helpers.McpClient(self.home)
        self.addCleanup(client.close)
        is_error, res = client.call(
            "gate_record",
            {"repo": self.repo, "change": "mcp-ch", "verdict": "HOLD", "gap": "missing rollback"},
        )
        self.assertFalse(is_error, res)
        self.assertEqual(res["verdict"], "HOLD")
        self.assertEqual(res["gap"], "missing rollback")


if __name__ == "__main__":
    unittest.main()
