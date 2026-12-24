# Design: Slice Tasks, Ephemeral Task Worktrees, Cube Grid, and Human Review Gate

## Context

Gauntlet currently tracks work at the vertical-slice level (`slices.<slice>` in `~/.local/state/gauntlet/<loop>.json`), creating one worktree and branch per slice (`gauntlet/<loop>/<slice>`). Operators want each slice decomposed into smaller human-reviewable tasks (`t1..tN` scoped per slice), executed in isolated ephemeral task worktrees merged `--no-ff` into the slice branch, visualized as a cube grid in `progress.html` and Factory Floor, and optionally gated on human approval before a slice merges into the integration branch.

This design adheres to PRD 001–005 invariants:
- Single-file Python 3.9+ stdlib + git server (`plugins/gauntlet/server/gauntlet.py`).
- Single source of truth for agents (`plugins/gauntlet/agents/*.md`), regenerated into `pi-agents/` and `agy-plugins/` with drift checks.
- Read-only `eta` and `zeta` preserved on all harnesses.
- Self-contained HTML/CSS-only `progress.html` with no scripts or external assets.

## Decisions

### D1. Task Identifiers, Loop State Schema, and `status` Summary (Additive, Backward-Compatible)

- Task IDs match `^t[1-9][0-9]*$` (`t1`, `t2`, ..., `t100`), scoped per slice.
- Valid task statuses (`TASK_STATUSES`): `queued`, `building`, `review`, `hold`, `pass`, `merged`, `stopped`.
- Each slice object in `~/.local/state/gauntlet/<loop>.json` gains an optional `tasks` dict keyed by task ID (`t1`, `t2`, ...), preserving insertion order:
  ```json
  "tasks": {
    "t1": {
      "id": "t1",
      "title": "Add schema types",
      "depends_on": [],
      "status": "review",
      "round": 1,
      "branch": "gauntlet-task/my-loop/auth/t1",
      "worktree": "/home/lars/.local/state/gauntlet/worktrees/my-loop/auth/t1",
      "base_commit": "abc1234...",
      "head_commit": "def5678...",
      "merge_commit": "9876543...",
      "history": [],
      "summary": "Added token types and validation tests",
      "verdict": null,
      "started": "2026-12-24T14:00:00-05:00",
      "updated": "2026-12-24T14:04:00-05:00",
      "merged_at": "2026-12-24T14:04:00-05:00",
      "removed": "2026-12-24T14:04:01-05:00"
    }
  }
  ```
- **`status` task-summary contract (legacy-safe):**
  - When no slice in a loop has a non-empty `tasks` dict, `status()["loops"][i]` omits the `"tasks"` key entirely so legacy loop payloads stay byte-compatible with existing callers and tests.
  - When at least one slice in a loop has a non-empty `tasks` dict, `status()["loops"][i]` includes `"tasks"`:
    ```json
    "tasks": {
      "total": 3,
      "by_status": {"queued": 1, "building": 1, "review": 1},
      "slices": {
        "auth": [
          {"id": "t1", "title": "Add schema types", "status": "review", "round": 1, "merge_commit": "9876543..."},
          {"id": "t2", "title": "Add token logic", "status": "building", "round": 1, "merge_commit": null}
        ]
      }
    }
    ```
- **Alternative considered:** Bump `schema` from `1` to `2`. Rejected because additive optional fields keep legacy loops readable without migration.

### D2. Loop State Serialization Lock (Zero Sidecar Files)

- Wrap every loop state read-modify-write in `_state_guard()`, acquiring an exclusive `fcntl.flock` on the directory file descriptor of `state_dir()` (`os.open(state_dir(), os.O_RDONLY)` — the same kernel mechanism already used by `_locks_guard()` in `gauntlet.py`).
- Using the directory fd creates **zero** sidecar lock files inside `state_dir()`, preserves the existing `os.listdir(state_dir()) == ["<loop>.json"]` invariant across all legacy tests, and avoids lock-file unlink inode races.
- Note: `_state_guard()` and `_locks_guard()` MUST NOT be nested in the same call path (since both flock `state_dir()`); `task_merge` acquires the slice merge lock via `_locks_guard()` and reads/writes loop state outside `_locks_guard()` (or uses a re-entrant in-process depth counter for the directory fd lock).
- **Alternative considered:** Per-loop `.state.lock` files inside `state_dir()`. Rejected because they violate `state_dir()` cleanliness assertions in existing tests, and unlinking them creates an inode race.

### D3. MCP Tool Contracts, CLI Syntax, Error Codes, and Ephemeral Task Worktrees

- Extend `_JSON_TYPES` in `gauntlet.py` with `"array": list` so MCP schemas accept array parameters cleanly.
- Task worktree path: `<state_dir>/worktrees/<loop>/<slice>/<task>` (under `~/.local/state/gauntlet/worktrees/`). Placing ephemeral task worktrees under `state_dir()` avoids cluttering `~/Work/` and keeps tests isolated via `HOME`.
- Task branch name (namespaced under `gauntlet-task/` to avoid git ref D/F collision with slice branch `refs/heads/gauntlet/<loop>/<slice>`):
  - Round 1: `gauntlet-task/<loop>/<slice>/<task>`
  - Round `R > 1` (re-opening a previously merged task): `gauntlet-task/<loop>/<slice>/<task>-r<R>`.

#### Exact tool schemas, CLI grammar, return payloads, and error codes

1. **`task_plan`**
   - **MCP `inputSchema`:** required `["loop", "slice", "tasks"]`; `loop` (`string`), `slice` (`string`), `tasks` (`array` of objects `{id: string, title: string, depends_on?: string[]}`).
   - **CLI:** `gauntlet task plan <loop> <slice> (--tasks-json <json> | --file <path>)` (mutually exclusive required flag; CLI parses JSON array and passes `tasks` to `call_tool`). Invalid JSON or unreadable file returns error `invalid_task`.
   - **Validation & error codes:**
     - Invalid `loop` or `slice` -> `invalid_id` (`kind="loop"|"slice"`).
     - Missing loop -> `unknown_loop`.
     - Invalid task `id` (does not match `^t[1-9][0-9]*$`) -> `invalid_id` (`kind="task"`).
     - Empty `tasks`, non-object item, missing/non-string/empty `title`, duplicate `id`, non-list `depends_on`, self-dependency, unknown `depends_on` target (not in slice's planned task IDs), or dependency cycle (detected via DFS) -> `invalid_task`.
   - **Re-planning:** Idempotent merge by `id`: existing tasks preserve runtime fields (`status`, `round`, `branch`, `worktree`, `base_commit`, `head_commit`, `merge_commit`, `history`, `summary`, `verdict`, timestamps) while updating `title` and `depends_on`; new tasks initialize with `status: "queued"`, `round: 1`, `history: []`. Existing tasks with `status != "queued"` are never dropped on re-plan.
   - **Returns:** `{"loop": loop, "slice": slice, "tasks": {id: task_obj, ...}}`.

2. **`task_start`**
   - **MCP `inputSchema`:** required `["loop", "slice", "task"]`; `loop` (`string`), `slice` (`string`), `task` (`string`), `title` (`string`, optional).
   - **CLI:** `gauntlet task start <loop> <slice> <task> [--title <text>]`.
   - **Behavior:**
     1. Validates `loop`, `slice`, `task` (`invalid_id`) and verifies the loop and slice worktree/branch exist (`unknown_loop`).
     2. Refuses if the task's worktree path or target branch already exists or task is currently `building` (`exists`).
     3. If the task already has a `merge_commit` (re-opening), appends `{round, base_commit, head_commit, merge_commit, merged_at}` to `history`, increments `round`, and targets branch `gauntlet-task/<loop>/<slice>/<task>-r<round>`.
     4. Resolves slice branch HEAD (`base_commit`), runs `git worktree add -q -b <branch> <path> <base_commit>`, symlinks project `shared` folders (`config_invalid` if missing in integration worktree), and calls `_exclude`.
     5. Records `status: "building"`, `round`, `branch`, `worktree`, `base_commit`, `started`, `updated`, clears `removed` and `merge_commit` for the new round.
   - **Returns:** `{"loop": loop, "slice": slice, "task": task, "round": round, "branch": branch, "worktree": path, "base_commit": base, "shared": shared}`.

3. **`task_update`**
   - **MCP `inputSchema`:** required `["loop", "slice", "task"]`; `loop` (`string`), `slice` (`string`), `task` (`string`), `status` (`string`, optional, enum `queued|building|review|hold|pass|merged|stopped`), `summary` (`string`, optional), `head_commit` (`string`, optional), `verdict` (`string`, optional).
   - **CLI:** `gauntlet task update <loop> <slice> <task> [--status <status>] [--summary <text>] [--head-commit <sha>] [--verdict <text>]`.
   - **Validation & error codes:** `invalid_id` (bad loop/slice/task), `unknown_loop` (missing loop, slice, or task), `invalid_status` (invalid status string). All four update fields are optional; supplied fields overwrite only those keys on `slices.<slice>.tasks.<task>` and bump `updated`.
   - **Returns:** `{"loop": loop, "slice": slice, "task": task, "state": task_obj}`.

4. **`task_merge`**
   - **MCP `inputSchema`:** required `["loop", "slice", "task"]`; `loop` (`string`), `slice` (`string`), `task` (`string`), `message` (`string`, optional).
   - **CLI:** `gauntlet task merge <loop> <slice> <task> [--message <text>]`.
   - **Slice merge lock contract:**
     - Stored in dedicated subdirectory `<state_dir>/slice-locks/<loop>--<slice>.lock` so it never collides with top-level integration locks (`<repo>--<branch>.lock`) or `_held_locks()` in `status()`.
     - Lock JSON schema: `{"loop": loop, "slice": slice, "task": task, "acquired": now_iso()}`.
     - Holder identity is `"task"` (two competing tasks share the same `loop` and `slice`). Protected by `_locks_guard()`, stale after `LOCK_STALE` (30 minutes).
     - If held by another `task` (`current.get("task") != task`) and `not current["stale"]`: raises `GauntletError("lock_held", ..., holder=current.get("task"), acquired=current["acquired"], lock=path)`. Same-task re-acquire refreshes timestamp; stale locks are atomically replaced; released via `os.unlink(path)` in `finally` (only when still held by `task`).
   - **Behavior:**
     1. Acquires the slice merge lock for `(loop, slice)` held by `task`.
     2. Verifies task worktree and slice worktree exist (`unknown_loop`), both are clean (`dirty`), and task branch has >= 1 commit ahead of `base_commit` (`no_commits`).
     3. Runs `git -C <slice_worktree> merge --no-ff -m <msg> <task_branch>` (default message: `task(<slice>/<task>): <title>`, or `task(<slice>/<task> r<round>): <title>` when `round > 1`). On conflict, runs `git -C <slice_worktree> merge --abort`, releases slice lock in `finally`, leaves task worktree intact, and raises `merge_conflict`.
     4. Records `head_commit`, `merge_commit`, `status: "review"`, `merged_at`, updates slice `commit` to `merge_commit`, removes task worktree and task branch immediately, records `removed`, and releases the slice lock in `finally`.
   - **Returns:** `{"loop": loop, "slice": slice, "task": task, "round": round, "base_commit": base, "head_commit": head, "merge_commit": merge_sha, "removed": {"worktree": path, "branch": branch}}`.

5. **`task_rm`**
   - **MCP `inputSchema`:** required `["loop", "slice"]`; `loop` (`string`), `slice` (`string`), `task` (`string`, optional — checks all tasks in slice when omitted).
   - **CLI:** `gauntlet task rm <loop> <slice> [task]`.
   - **Behavior:** Checks `_blockers(repo, slice_branch, task_path, task_branch)` (using `repo` as git cwd); removes clean merged task worktrees/branches and reports dirty or unmerged ones under `kept` with `reason` and `commits`. Error codes: `invalid_id`, `unknown_loop`.
   - **Returns:** `{"removed": [{"task": id, "worktree": path, "branch": branch}], "kept": [{"task": id, "worktree": path, "branch": branch, "reason": str, "commits": [sha]}]}`.
   - **Interaction with `worktree_rm` and `status`:**
     - Before removing a slice worktree/branch, `worktree_rm` checks any remaining tasks in that slice via `task_rm` logic: clean merged task worktrees/branches are removed first; if any task is dirty or unmerged into the slice branch, `worktree_rm` keeps the slice with reason `"tasks kept (<id>, ...)"` (which also keeps the linked integration worktree per Q1b so `shared` symlinks never dangle).
     - `_loop_worktrees(state)` in `status()` also includes any existing task worktree on disk as `{"name": "<slice>/<task>", "path": realpath, "branch": branch}` and sets `leftover: true` on finished loops when any task worktree remains on disk.

6. **`review_check`**
   - **MCP `inputSchema`:** required `["loop", "slice"]`; `loop` (`string`), `slice` (`string`).
   - **CLI:** `gauntlet review check <loop> <slice>`.
   - **Returns:** `{"loop": loop, "slice": slice, "gate": "none"|"human", "allowed": bool, "status": "skipped"|"approved"|"pending"|"changes_requested", "blocking": [{"task": id, "decision": str, "stale": bool, "note": str}], "tasks": {...}}`. Error codes: `invalid_id`, `unknown_loop`, `config_missing`, `config_invalid`, `review_unavailable`.

### D4. Optional Human Approval Gate (`.gauntlet.json` + `review_check`)

- `.gauntlet.json` gains an optional `review` object:
  ```json
  "review": {
    "gate": "none",
    "factoryfloor_url": "http://127.0.0.1:7420"
  }
  ```
- Defaults when omitted: `{"gate": "none", "factoryfloor_url": "http://127.0.0.1:7420"}`.
- Validation in `config_read`:
  - `review` must be a dict with only `gate` and/or `factoryfloor_url`.
  - `gate` must be `"none"` or `"human"`.
  - `factoryfloor_url` must be a non-empty string starting with `http://` or `https://`.
- **Expected Factory Floor wire contract** (`GET <factoryfloor_url>/api/v1/reviews?loop=<loop>&slice=<slice>`):
  - HTTP `200`, JSON object with required keys `status` (`"approved" | "pending" | "changes_requested"`) and `tasks` (JSON object keyed by task ID, or `"slice"` for legacy slices without decomposed tasks):
    ```json
    {
      "loop": "my-loop",
      "slice": "auth",
      "status": "approved",
      "tasks": {
        "t1": {
          "decision": "approved",
          "note": "",
          "reviewed_commit": "abc1234",
          "current_commit": "abc1234",
          "reviewed_round": 1,
          "current_round": 1,
          "stale": false,
          "updated_at": "2026-12-24T14:00:00-05:00"
        }
      }
    }
    ```
  - Each entry in `tasks` MUST be an object containing required `decision` (string) and `stale` (boolean), plus optional `note` (string, default `""`), `reviewed_commit`, `current_commit`, `reviewed_round`, `current_round`, and `updated_at`.
- **`review_check(loop, slice)` evaluation rules:**
  - Loads loop state and project config.
  - When `gate == "none"`: returns `{"loop": loop, "slice": slice, "gate": "none", "allowed": True, "status": "skipped", "blocking": [], "tasks": {}}` without making any network call.
  - When `gate == "human"`: sends HTTP GET (stdlib `urllib.request`, 5s timeout) to `<factoryfloor_url>/api/v1/reviews?loop=<loop>&slice=<slice>`.
  - **Fail-closed shape & transport check:** On timeout, connection error, non-200 HTTP status, invalid JSON, non-object payload, missing/invalid `status`, non-object `tasks`, or any task entry lacking string `decision` or boolean `stale`: raises `GauntletError("review_unavailable", ...)`.
  - **Required task IDs:** All task IDs recorded in `state["slices"][slice]["tasks"]` (in order); if the slice has no decomposed tasks (`tasks` absent or empty), verifies the single legacy key `"slice"`.
  - **Blocking list:** For each required task ID `tid`:
    - Missing from `response["tasks"]` -> append `{"task": tid, "decision": "pending", "stale": False, "note": "not reported by Factory Floor"}`.
    - Present with `decision != "approved"` or `stale == True` -> append `{"task": tid, "decision": entry["decision"], "stale": entry["stale"], "note": entry.get("note") or ""}`.
  - **Result & precedence:**
    - `allowed = (response["status"] == "approved" and len(blocking) == 0)`.
    - If `allowed`: `status = "approved"`.
    - Else if `response["status"] == "changes_requested"` or any `b` in `blocking` has `b["decision"] == "changes_requested" and not b["stale"]`: `status = "changes_requested"`.
    - Else: `status = "pending"`.

### D5. Self-Contained CSS Cube Grid and Detail Anchors in `progress.html`

- Add a `<h2>Work Grid</h2>` section directly under Summary in `plugins/gauntlet/skills/gauntlet-loop/references/progress.html`.
- Each slice renders a labeled row containing a CSS flex/grid strip of compact cubes (`28px × 28px`, `border-radius: 5px`, monospace label `t1`, `t2`, ...), where each cube is an `<a class="cube {{STATUS_CLASS}}" href="#{{SLICE_SLUG}}-{{TASK_ID}}" title="{{SLICE_NAME}}/{{TASK_ID}} · {{STATUS_LABEL}} · {{TASK_TITLE}}">`.
- Active work signifier: cubes with class `building` or `review` show a crisp corner activity dot + subtle CSS `@keyframes pulse-ring` animation, disabled cleanly inside `@media (prefers-reduced-motion: reduce)`.
- Legacy fallback: if a slice has no tasks, render a single wider slice cube (`<a class="cube slice-cube {{STATUS_CLASS}}" href="#{{SLICE_SLUG}}">{{SLICE_NAME}}</a>`).
- **Matching anchor targets:**
  - Every slice row in `<h2>Slices</h2>` carries `<tr id="{{SLICE_SLUG}}">`, matching legacy cube `href="#{{SLICE_SLUG}}"`.
  - Add a `<h2>Tasks</h2>` table (optional block omitted for legacy taskless loops) with one `<tr id="{{SLICE_SLUG}}-{{TASK_ID}}">` row per task, matching task cube `href="#{{SLICE_SLUG}}-{{TASK_ID}}"`, with columns: `Task` (`{{SLICE_NAME}}/{{TASK_ID}}` + `{{TASK_TITLE}}`), `Status` (`<span class="status {{TASK_STATUS_CLASS}}">{{TASK_STATUS_LABEL}}</span>`), `Round` (`{{TASK_ROUND}}`), `Commits` (`{{TASK_BASE}}..{{TASK_HEAD}}` / `{{TASK_MERGE}}`), and `Summary / Verdict` (`{{TASK_SUMMARY}}`).
- Zero `<script>` tags, zero external fonts/CSS/images, full `prefers-color-scheme: dark` parity.

### D6. Multi-Harness Parity

- Update `plugins/gauntlet/agents/{delta,alpha,epsilon,gamma}.md` as single source of truth.
- Add the 6 new server tools (`task_plan`, `task_start`, `task_update`, `task_merge`, `task_rm`, `review_check`) to `epsilon.md`'s `tools` (`mcp__plugin_gauntlet_gauntlet__<tool>`) and `pi-tools` (`mcp:gauntlet/<tool>`).
- Leave `eta.md` and `zeta.md` read-only tool lists untouched.
- Run `scripts/build_pi_agents.py` and `scripts/build_agy_plugin.py` and verify `--check` passes in the test suite.

## Risks & Mitigations

| Risk | Mitigation |
|---|---|
| Merge conflict during `task_merge` leaves slice worktree half-merged | `task_merge` runs `git merge --abort` on failure, releases the slice lock in `finally`, and leaves the task worktree intact for `alpha` to rebase/resolve. |
| Parallel `alpha` CLI calls corrupt `~/.local/state/gauntlet/<loop>.json` | Per-loop `fcntl.flock` around load-modify-save plus existing atomic `os.replace`. |
| Unreachable Factory Floor silently bypasses human gate | `review_check` fails closed with `review_unavailable` when `review.gate == "human"`. |
| Existing loops/configs break after upgrade | `tasks` on slices and `review` in `.gauntlet.json` are optional with backward-compatible defaults; legacy tests remain unchanged. |
| Agent harness drift across Claude Code, pi, and agy | Regenerate via `build_pi_agents.py` and `build_agy_plugin.py` and verify via existing `test_harness_tools.py` + agy check tests. |

## Migration and Rollback Plan

1. **Expand**: Add optional `tasks` dict on slices, optional `review` config block, new CLI/MCP tools, and additive CSS cube grid block in `progress.html`. Existing loops continue reading and writing `schema: 1` seamlessly.
2. **Adopt**: New loops decomposed by `delta` populate `tasks` via `task_plan` and use `task_start` / `task_update` / `task_merge`. Projects opt into `review.gate = "human"` per `.gauntlet.json`.
3. **Rollback**: Because all state and config fields are additive and optional, reverting the commit restores previous behavior cleanly without breaking any loop state JSON files or git branches. Any lingering task worktrees under `~/.local/state/gauntlet/worktrees/` can be removed with `git worktree remove` or `gauntlet task rm`.
