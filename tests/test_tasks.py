"""slice-task-worktrees: task planning, ephemeral task worktrees, --no-ff slice merges,
slice locks, safe cleanup, concurrent state locking, and status task summaries."""

import json
import os
import subprocess
import sys
import unittest

import helpers

CONFIG = {
    "integration_branch": "main",
    "shared": ["vendor_shared"],
    "checks": [{"name": "test", "command": "true"}],
}


class TaskTestCase(unittest.TestCase):
    def setUp(self):
        self._home = helpers.fake_home()
        self.home = self._home.__enter__()
        self.addCleanup(self._home.__exit__, None, None, None)
        self.server = helpers.load_server()
        self.repo = helpers.make_repo(self.home, "proj", config=CONFIG)
        os.makedirs(os.path.join(self.repo, "vendor_shared"), exist_ok=True)
        with open(os.path.join(self.repo, "vendor_shared", "marker.txt"), "w") as f:
            f.write("shared\n")
        self.state_dir = os.path.join(self.home, ".local", "state", "gauntlet")
        self.server.loop_start(loop="demo", repo=self.repo, change="task-change")
        self.wt = self.server.worktree_new(loop="demo", slice="auth")

    def commit_file(self, cwd, name, content, message):
        path = os.path.join(cwd, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        helpers.git(cwd, "add", name)
        helpers.git(cwd, "commit", "-q", "-m", message)
        return helpers.git(cwd, "rev-parse", "HEAD")


class TaskPlanAndUpdateTest(TaskTestCase):
    def test_plan_tasks_and_replan_preserves_started_tasks(self):
        res = self.server.task_plan(
            loop="demo",
            slice="auth",
            tasks=[
                {"id": "t1", "title": "Add types", "depends_on": []},
                {"id": "t2", "title": "Add logic", "depends_on": ["t1"]},
            ],
        )
        self.assertEqual(list(res["tasks"]), ["t1", "t2"])
        self.assertEqual(res["tasks"]["t1"]["status"], "queued")
        self.assertEqual(res["tasks"]["t1"]["round"], 1)
        self.assertEqual(res["tasks"]["t1"]["history"], [])

        # Start t1, then re-plan adding t3 and updating t2's title
        self.server.task_start(loop="demo", slice="auth", task="t1")
        res2 = self.server.task_plan(
            loop="demo",
            slice="auth",
            tasks=[
                {"id": "t1", "title": "Add schema types", "depends_on": []},
                {"id": "t2", "title": "Add token logic", "depends_on": ["t1"]},
                {"id": "t3", "title": "Add handler", "depends_on": ["t2"]},
            ],
        )
        self.assertEqual(res2["tasks"]["t1"]["status"], "building")
        self.assertEqual(res2["tasks"]["t1"]["title"], "Add schema types")
        self.assertEqual(res2["tasks"]["t3"]["status"], "queued")

    def test_task_plan_purpose_persistence_replan_validation_and_status_fallback(self):
        res = self.server.task_plan(
            loop="demo",
            slice="auth",
            tasks=[
                {"id": "t1", "title": "Discover projects", "purpose": "Scan workspace roots for factory markers"},
                {"id": "t2", "title": "Render cube strip"},
            ],
        )
        self.assertEqual(res["tasks"]["t1"]["purpose"], "Scan workspace roots for factory markers")
        self.assertEqual(res["tasks"]["t2"]["purpose"], "Render cube strip")

        # Re-plan without purpose on t1 preserves explicit purpose; updating purpose overwrites it
        res2 = self.server.task_plan(
            loop="demo",
            slice="auth",
            tasks=[
                {"id": "t1", "title": "Discover projects v2"},
                {"id": "t2", "title": "Render cube strip", "purpose": "Display 11px project cubes on workflow rail"},
            ],
        )
        self.assertEqual(res2["tasks"]["t1"]["purpose"], "Scan workspace roots for factory markers")
        self.assertEqual(res2["tasks"]["t2"]["purpose"], "Display 11px project cubes on workflow rail")

        # Blank or non-string purpose fails with invalid_task
        for bad_purpose in ("   ", "", 42):
            with self.subTest(bad_purpose=bad_purpose):
                with self.assertRaises(self.server.GauntletError) as ctx:
                    self.server.task_plan(
                        loop="demo", slice="auth", tasks=[{"id": "t1", "title": "Ok", "purpose": bad_purpose}]
                    )
                self.assertEqual(ctx.exception.code, "invalid_task")

        # Legacy task dict without purpose falls back to title in status()
        state = self.server.load_loop("demo")
        state["slices"]["auth"]["tasks"]["t2"].pop("purpose", None)
        self.server.save_loop(state)

        entry = [e for e in self.server.status()["loops"] if e["loop"] == "demo"][0]
        by_id = {t["id"]: t for t in entry["tasks"]["slices"]["auth"]}
        self.assertEqual(by_id["t1"]["purpose"], "Scan workspace roots for factory markers")
        self.assertEqual(by_id["t2"]["purpose"], "Render cube strip")

    def test_plan_rejects_invalid_id_duplicate_unknown_dep_and_cycle(self):
        with self.assertRaises(self.server.GauntletError) as ctx:
            self.server.task_plan(loop="demo", slice="auth", tasks=[{"id": "task-1", "title": "Bad"}])
        self.assertEqual(ctx.exception.code, "invalid_id")
        self.assertEqual(ctx.exception.details["kind"], "task")

        for bad_tasks in (
            [],
            [{"id": "t1", "title": "A"}, {"id": "t1", "title": "Dup"}],
            [{"id": "t1", "title": "A", "depends_on": ["t99"]}],
            [{"id": "t1", "title": "A", "depends_on": ["t1"]}],
            [{"id": "t1", "title": "A", "depends_on": ["t2"]}, {"id": "t2", "title": "B", "depends_on": ["t1"]}],
            [{"id": "t1", "title": "   "}],
        ):
            with self.subTest(bad_tasks=bad_tasks):
                with self.assertRaises(self.server.GauntletError) as ctx:
                    self.server.task_plan(loop="demo", slice="auth", tasks=bad_tasks)
                self.assertEqual(ctx.exception.code, "invalid_task")

    def test_update_fields_and_reject_invalid_status(self):
        self.server.task_plan(loop="demo", slice="auth", tasks=[{"id": "t1", "title": "Types"}])
        res = self.server.task_update(
            loop="demo", slice="auth", task="t1", status="hold", head_commit="abc1234", verdict="missing error path", summary="blocked"
        )
        self.assertEqual(res["state"]["status"], "hold")
        self.assertEqual(res["state"]["head_commit"], "abc1234")
        self.assertEqual(res["state"]["verdict"], "missing error path")
        self.assertEqual(res["state"]["summary"], "blocked")

        with self.assertRaises(self.server.GauntletError) as ctx:
            self.server.task_update(loop="demo", slice="auth", task="t1", status="banana")
        self.assertEqual(ctx.exception.code, "invalid_status")

    def test_concurrent_updates_across_processes_do_not_lose_writes_or_leave_sidecar_files(self):
        tasks = [{"id": f"t{i}", "title": f"Task {i}"} for i in range(1, 11)]
        self.server.task_plan(loop="demo", slice="auth", tasks=tasks)
        env = dict(os.environ, HOME=self.home)
        procs = [
            subprocess.Popen(
                [sys.executable, helpers.SERVER, "task", "update", "demo", "auth", f"t{i}", "--status", "building", "--summary", f"s{i}"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for i in range(1, 11)
        ]
        for proc in procs:
            out, err = proc.communicate(timeout=15)
            self.assertEqual(proc.returncode, 0, out + err)

        state = self.server.load_loop("demo")
        for i in range(1, 11):
            t = state["slices"]["auth"]["tasks"][f"t{i}"]
            self.assertEqual(t["status"], "building")
            self.assertEqual(t["summary"], f"s{i}")
        # Zero sidecar lock files inside state_dir()
        self.assertEqual(os.listdir(self.state_dir), ["demo.json"])


class TaskWorktreeAndMergeTest(TaskTestCase):
    def test_full_task_lifecycle_non_ff_merge_cleanup_and_round2_reopen(self):
        self.server.task_plan(
            loop="demo",
            slice="auth",
            tasks=[{"id": "t1", "title": "Add auth schema"}],
        )
        started = self.server.task_start(loop="demo", slice="auth", task="t1")
        self.assertEqual(started["branch"], "gauntlet-task/demo/auth/t1")
        self.assertEqual(started["round"], 1)
        self.assertTrue(os.path.isdir(started["worktree"]))
        self.assertTrue(os.path.islink(os.path.join(started["worktree"], "vendor_shared")))
        self.assertEqual(helpers.git(started["worktree"], "status", "--porcelain"), "")

        # Duplicate start while building is refused
        with self.assertRaises(self.server.GauntletError) as ctx:
            self.server.task_start(loop="demo", slice="auth", task="t1")
        self.assertEqual(ctx.exception.code, "exists")

        # Empty merge refused
        with self.assertRaises(self.server.GauntletError) as ctx:
            self.server.task_merge(loop="demo", slice="auth", task="t1")
        self.assertEqual(ctx.exception.code, "no_commits")

        # Dirty merge refused
        with open(os.path.join(started["worktree"], "dirty.txt"), "w") as f:
            f.write("uncommitted\n")
        with self.assertRaises(self.server.GauntletError) as ctx:
            self.server.task_merge(loop="demo", slice="auth", task="t1")
        self.assertEqual(ctx.exception.code, "dirty")
        os.unlink(os.path.join(started["worktree"], "dirty.txt"))

        # Commit and merge --no-ff into slice branch
        head_sha = self.commit_file(started["worktree"], "auth.txt", "v1\n", "feat(auth): add schema")
        merged = self.server.task_merge(loop="demo", slice="auth", task="t1")
        self.assertEqual(merged["head_commit"], head_sha)
        self.assertFalse(os.path.exists(started["worktree"]))
        self.assertFalse(self.server._branch_exists(self.repo, started["branch"]))

        # Verify --no-ff merge commit has 2 parents and second parent == head_sha
        parents = helpers.git(self.wt["worktree"], "rev-list", "--parents", "-n", "1", merged["merge_commit"]).split()
        self.assertEqual(len(parents), 3)
        self.assertEqual(parents[2], head_sha)

        t1_state = self.server.load_loop("demo")["slices"]["auth"]["tasks"]["t1"]
        self.assertEqual(t1_state["status"], "review")
        self.assertEqual(t1_state["merge_commit"], merged["merge_commit"])

        # Re-open t1 for round 2 (e.g. after HOLD / human Request Changes)
        r2 = self.server.task_start(loop="demo", slice="auth", task="t1")
        self.assertEqual(r2["round"], 2)
        self.assertEqual(r2["branch"], "gauntlet-task/demo/auth/t1-r2")
        t1_r2 = self.server.load_loop("demo")["slices"]["auth"]["tasks"]["t1"]
        self.assertEqual(len(t1_r2["history"]), 1)
        self.assertEqual(t1_r2["history"][0]["merge_commit"], merged["merge_commit"])

        head_r2 = self.commit_file(r2["worktree"], "auth.txt", "v2\n", "fix(auth): address feedback")
        merged_r2 = self.server.task_merge(loop="demo", slice="auth", task="t1")
        self.assertEqual(merged_r2["round"], 2)
        self.assertEqual(merged_r2["head_commit"], head_r2)
        self.assertFalse(os.path.exists(r2["worktree"]))

    def test_merge_conflict_aborts_cleanly_and_preserves_task_worktree(self):
        self.server.task_plan(
            loop="demo",
            slice="auth",
            tasks=[{"id": "t1", "title": "Edit shared file"}],
        )
        t1 = self.server.task_start(loop="demo", slice="auth", task="t1")
        self.commit_file(t1["worktree"], "conflict.txt", "from task\n", "task edit")
        self.commit_file(self.wt["worktree"], "conflict.txt", "from slice\n", "slice edit")

        with self.assertRaises(self.server.GauntletError) as ctx:
            self.server.task_merge(loop="demo", slice="auth", task="t1")
        self.assertEqual(ctx.exception.code, "merge_conflict")
        # Slice worktree is clean (merge aborted), task worktree still exists, slice lock released
        self.assertEqual(helpers.git(self.wt["worktree"], "status", "--porcelain"), "")
        self.assertTrue(os.path.isdir(t1["worktree"]))
        self.assertFalse(os.path.exists(self.server._slice_lock_path("demo", "auth")))

    def test_slice_merge_lock_blocks_other_task_and_is_isolated_from_status_lock(self):
        self.server.task_plan(
            loop="demo",
            slice="auth",
            tasks=[{"id": "t1", "title": "One"}, {"id": "t2", "title": "Two"}],
        )
        t2 = self.server.task_start(loop="demo", slice="auth", task="t2")
        self.commit_file(t2["worktree"], "two.txt", "2\n", "commit two")

        # Hold slice merge lock as t1
        self.server._slice_lock_acquire("demo", "auth", "t1")
        try:
            # status() must NOT report the slice lock as the loop's integration lock
            loop_entry = [e for e in self.server.status()["loops"] if e["loop"] == "demo"][0]
            self.assertIsNone(loop_entry["lock"])

            with self.assertRaises(self.server.GauntletError) as ctx:
                self.server.task_merge(loop="demo", slice="auth", task="t2")
            self.assertEqual(ctx.exception.code, "lock_held")
            self.assertEqual(ctx.exception.details["holder"], "t1")
            self.assertIn("acquired", ctx.exception.details)
            self.assertIn("lock", ctx.exception.details)
        finally:
            self.server._slice_lock_release("demo", "auth", "t1")

    def test_task_rm_worktree_rm_guard_and_status_leftover_and_summary(self):
        self.server.task_plan(loop="demo", slice="auth", tasks=[{"id": "t1", "title": "Unmerged"}])
        t1 = self.server.task_start(loop="demo", slice="auth", task="t1")
        sha = self.commit_file(t1["worktree"], "u.txt", "unmerged\n", "unmerged work")

        # task_rm refuses unmerged task
        rm_res = self.server.task_rm(loop="demo", slice="auth")
        self.assertEqual(rm_res["removed"], [])
        self.assertEqual(len(rm_res["kept"]), 1)
        self.assertIn(sha, rm_res["kept"][0]["commits"])

        # worktree_rm refuses deleting slice while unmerged task exists
        wt_rm = self.server.worktree_rm(loop="demo", slice="auth")
        self.assertEqual(wt_rm["removed"], [])
        self.assertEqual(len(wt_rm["kept"]), 1)
        self.assertIn("tasks kept (t1)", wt_rm["kept"][0]["reason"])

        # status reports task summary + leftover task worktree when loop ends
        self.server.loop_end(loop="demo", status="stopped")
        entry = [e for e in self.server.status()["loops"] if e["loop"] == "demo"][0]
        self.assertTrue(entry["leftover"])
        self.assertIn("auth/t1", [w["name"] for w in entry["worktrees"]])
        self.assertEqual(entry["tasks"]["total"], 1)
        self.assertEqual(entry["tasks"]["by_status"]["building"], 1)
        self.assertEqual(entry["tasks"]["slices"]["auth"][0]["id"], "t1")

        # Legacy loop without tasks omits "tasks" key
        self.server.loop_start(loop="legacy", repo=self.repo, change="legacy-change")
        legacy_entry = [e for e in self.server.status()["loops"] if e["loop"] == "legacy"][0]
        self.assertNotIn("tasks", legacy_entry)

    def test_cli_task_plan_json_and_mcp_array_schema(self):
        tasks_json = json.dumps([{"id": "t1", "title": "CLI Task"}])
        proc = subprocess.run(
            [sys.executable, helpers.SERVER, "task", "plan", "demo", "auth", "--tasks-json", tasks_json],
            env=dict(os.environ, HOME=self.home),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["tasks"]["t1"]["title"], "CLI Task")

        # MCP array call
        client = helpers.McpClient(self.home)
        self.addCleanup(client.close)
        is_error, res = client.call(
            "task_plan",
            {"loop": "demo", "slice": "auth", "tasks": [{"id": "t1", "title": "MCP Task"}, {"id": "t2", "title": "Second", "depends_on": ["t1"]}]},
        )
        self.assertFalse(is_error, res)
        self.assertEqual(list(res["tasks"]), ["t1", "t2"])


if __name__ == "__main__":
    unittest.main()
