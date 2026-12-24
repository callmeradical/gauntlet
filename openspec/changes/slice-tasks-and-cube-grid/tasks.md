# Tasks

## 1. Concurrency Lock & Config Schema
- [x] 1.1 Add loop state serialization lock (`_state_guard` via directory-fd `fcntl.flock` on `state_dir()`, creating zero sidecar files) around all loop state read-modify-write paths in `plugins/gauntlet/server/gauntlet.py`.
  - Verification: Concurrent multi-process test in `tests/test_tasks.py` performs parallel updates to 10 tasks in one loop, asserts zero lost writes, and existing `tests/test_state.py` `os.listdir(state_dir())` assertions remain green.
- [x] 1.2 Add optional `review` block validation (`gate`: `none|human`, `factoryfloor_url`) to `config_read` in `plugins/gauntlet/server/gauntlet.py` with backward-compatible defaults.
  - Verification: Unit tests in `tests/test_config.py` cover omitted `review`, valid `human` config, invalid `gate`, invalid URL, and unknown fields.

## 2. Task Lifecycle & Ephemeral Worktrees
- [x] 2.1 Implement `task_plan` and `task_update` (MCP tools + CLI `gauntlet task plan` / `gauntlet task update`) with `^t[1-9][0-9]*$` ID validation, `depends_on` validation, and allowed task status validation.
  - Verification: Unit and CLI tests in `tests/test_tasks.py` verify planning, status updates, invalid IDs/dependencies/statuses, and legacy loop compatibility.
- [x] 2.2 Implement `task_start` (MCP + CLI `gauntlet task start`) creating ephemeral task worktrees under `<state_dir>/worktrees/<loop>/<slice>/<task>`, branches `gauntlet-task/<loop>/<slice>/<task>` (and `-r<round>` on re-open with `history` preservation), and `shared` folder symlinks/exclusions.
  - Verification: Integration tests in `tests/test_tasks.py` verify fresh start, shared folder linking, duplicate active start refusal (`exists`), and round-2 re-open after merge preserving `history`.
- [x] 2.3 Implement slice-level merge locks and `task_merge` (MCP + CLI `gauntlet task merge`) performing `--no-ff` merges into the slice branch, recording `head_commit`/`merge_commit`/`status: "review"`, removing task worktree/branch immediately, and safely aborting on conflicts/dirty/empty states.
  - Verification: Integration tests in `tests/test_tasks.py` verify `--no-ff` merge commit parents, immediate cleanup, dirty refusal, empty refusal, conflict abort preserving task worktree, and slice lock contention (`lock_held`).
- [x] 2.4 Implement `task_rm` (MCP + CLI `gauntlet task rm`), guard `worktree_rm` against deleting slices/integration worktrees with dirty or unmerged tasks, and extend `status` (`_loop_worktrees` + task summaries) while keeping legacy loops compatible.
  - Verification: Tests in `tests/test_tasks.py` and `tests/test_status.py` verify unmerged/dirty task refusal (`kept` with SHAs), `worktree_rm` keeping slices with unmerged tasks, `status` flagging leftover task worktrees, and `status` task summaries on tasked vs legacy loops.

## 3. Human Review Gate
- [x] 3.1 Implement `review_check` (MCP + CLI `gauntlet review check`) with skip behavior when `gate == "none"`, HTTP query against Factory Floor when `gate == "human"`, stale/pending/changes_requested blocking output, and fail-closed `review_unavailable` on transport/parse errors.
  - Verification: Tests in `tests/test_review_gate.py` spin up a local stdlib `http.server` stub to verify `none`, `approved`, `pending`, `stale`, `changes_requested`, and unreachable server (`review_unavailable`).

## 4. Cube Grid Template & Agent Definitions
- [x] 4.1 Update `plugins/gauntlet/skills/gauntlet-loop/references/progress.html` with the self-contained CSS-only slice-grouped cube grid (`t1..tN`), active work pulse signifier with `prefers-reduced-motion` guard, dark mode colors, legacy slice cube fallback, slice row `id="{{SLICE_SLUG}}"` anchors, and the Tasks detail table with `id="{{SLICE_SLUG}}-{{TASK_ID}}"` anchors.
  - Verification: Template tests in `tests/test_skills.py` verify cube grid markup, status classes, matching `id` targets for both task and legacy slice cube `href` anchors, reduced-motion guard, dark mode support, and zero `<script` tags or external assets.
- [x] 4.2 Update `plugins/gauntlet/agents/delta.md`, `alpha.md`, `epsilon.md`, and `gamma.md` (plus `skills/gauntlet-loop/SKILL.md` and `docs/reference.md`) with slice-scoped task decomposition, ephemeral task worktree CLI workflow, `review_check` gate rules, cube grid reporting, and all 15 server tools on `epsilon`.
  - Verification: Agent tests in `tests/test_agents.py` and `tests/test_harness_tools.py` assert updated instructions, all 15 server tools on `epsilon`, and read-only enforcement on `eta` and `zeta`.

## 5. Harness Regeneration & Full Verification
- [x] 5.1 Run `scripts/build_pi_agents.py` and `scripts/build_agy_plugin.py` to synchronize generated harness files.
  - Verification: `python3 scripts/build_pi_agents.py --check && python3 scripts/build_agy_plugin.py --check && python3 -m unittest discover -s tests` all pass with exit code 0.
