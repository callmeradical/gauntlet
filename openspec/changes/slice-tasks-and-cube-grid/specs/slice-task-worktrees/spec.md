# Spec Delta: Slice Task Decomposition and Ephemeral Task Worktrees

## Purpose

Defines slice-scoped task decomposition (`t1..tN`), ephemeral per-task branches and worktrees merged non-fast-forward into slice branches, slice-level merge locks, round-qualified task re-opening, safe cleanup, and concurrent loop-state serialization.

## ADDED Requirements

### Requirement: Slice-scoped task decomposition by delta
The `delta` agent definition SHALL instruct the slicer to decompose every vertical slice (including the tracer) into an ordered list of human-reviewable tasks with slice-scoped identifiers starting at `t1` (`t1`, `t2`, ..., `tN`), each specifying a concise title, focused outcome, touched files or seams, verification check, and `depends_on` list (empty or prior task IDs within the same slice).

#### Scenario: Delta outputs slice-scoped tasks
- **WHEN** `delta.md` is inspected
- **THEN** it requires breaking each slice into human-reviewable tasks numbered `t1..tN` per slice with title, outcome, files/seams, verification, and `depends_on`.

### Requirement: Task planning and validation in loop state
The gauntlet server SHALL provide `task_plan` (MCP accepting `loop`, `slice`, and `tasks` array via `_JSON_TYPES["array"] = list`; CLI `gauntlet task plan <loop> <slice> (--tasks-json <json> | --file <path>)`) recording ordered tasks under `slices.<slice>.tasks`. Re-planning SHALL merge by `id` without dropping or resetting tasks already past `queued`.

#### Scenario: Plan tasks for a slice
- **WHEN** `task_plan` is called with tasks `t1` (`depends_on: []`) and `t2` (`depends_on: ["t1"]`) for slice `auth`
- **THEN** both tasks are saved under `slices.auth.tasks` with status `queued`, `round: 1`, and `history: []`, and `{"loop", "slice", "tasks"}` is returned.

#### Scenario: Reject invalid task identifier with invalid_id
- **WHEN** `task_plan` is called with task ID `task-1`
- **THEN** the server rejects the call with error `invalid_id` (`kind: "task"`) and leaves loop state unchanged.

#### Scenario: Reject duplicate ID, unknown dependency, or cycle with invalid_task
- **WHEN** `task_plan` is called with duplicate `t1`, `depends_on: ["t99"]`, or a cycle `t1 -> t2 -> t1`
- **THEN** the server rejects the call with error `invalid_task` and leaves loop state unchanged.

#### Scenario: Re-plan preserves started tasks
- **WHEN** `task_plan` is re-run on slice `auth` after `t1` is `building` to add `t3`
- **THEN** `t1` keeps its `building` status and runtime metadata while `t3` is added as `queued`.

### Requirement: Ephemeral task branch and worktree creation
The gauntlet server SHALL provide `task_start` (MCP and CLI `gauntlet task start`) to create an isolated branch (`gauntlet-task/<loop>/<slice>/<task>` or `-r<round>` on round > 1) and worktree under `<state_dir>/worktrees/<loop>/<slice>/<task>` from the slice branch HEAD. It SHALL symlink configured `shared` folders, exclude them via common `info/exclude`, and record `status: "building"`, `base_commit`, `branch`, `worktree`, and `round`.

#### Scenario: Start task t1 on a slice
- **WHEN** `task_start` is called for an active slice worktree on task `t1`
- **THEN** branch `gauntlet-task/<loop>/<slice>/t1` and its worktree are created at the slice HEAD, shared folders are symlinked, and task `t1` is recorded with `status: "building"`, `round: 1`, and `base_commit`.

#### Scenario: Re-open a previously merged task in a new round
- **WHEN** `task_start` is called for task `t1` after `t1` already has a recorded `merge_commit`
- **THEN** `t1`'s `round` increments to `2`, prior round commits are appended to `t1.history`, and a new branch `gauntlet-task/<loop>/<slice>/t1-r2` and worktree are created off the current slice HEAD.

#### Scenario: Refuse starting an already active task worktree
- **WHEN** `task_start` is called while `t1`'s worktree already exists
- **THEN** the server refuses with error `exists` without modifying the existing worktree.

### Requirement: Live task status updates and concurrent state locking
The gauntlet server SHALL provide `task_update` (MCP and CLI `gauntlet task update <loop> <slice> <task> [--status] [--summary] [--head-commit] [--verdict]`) where all four update fields are optional and `status` is validated against `queued|building|review|hold|pass|merged|stopped`. Every loop state read-modify-write SHALL be serialized via directory-fd `flock` on `state_dir()` without creating sidecar files in `state_dir()`.

#### Scenario: Update task status, head_commit, and summary
- **WHEN** `task_update` is called for `auth/t1` with `status: "hold"`, `head_commit: "abc1234"`, and `verdict: "missing error path"`
- **THEN** `slices.auth.tasks.t1` updates those fields and returns `{"loop", "slice", "task", "state"}` while preserving other tasks and slice fields.

#### Scenario: Reject invalid task status
- **WHEN** `task_update` is called with `status: "banana"`
- **THEN** the server rejects the call with error `invalid_status` (or MCP `-32602` enum validation error).

#### Scenario: Concurrent task updates do not lose writes
- **WHEN** multiple processes concurrently call `task_update` for different tasks (`t1`..`t10`) in the same loop
- **THEN** all 10 updates are present in the final loop state JSON file.

### Requirement: Non-fast-forward task merge with slice lock and immediate cleanup
The gauntlet server SHALL provide `task_merge` (MCP and CLI `gauntlet task merge <loop> <slice> <task> [--message]`) to acquire an isolated slice lock (`<state_dir>/slice-locks/<loop>--<slice>.lock`), verify clean worktrees and commits ahead of `base_commit`, merge `--no-ff` into the slice branch, record `head_commit`/`merge_commit`/`status: "review"`, remove the task worktree and branch, and release the lock.

#### Scenario: Merge a completed task into its slice branch
- **WHEN** `task_merge` runs after a commit is made in `t1`'s worktree
- **THEN** the slice branch gains a `--no-ff` merge commit whose second parent is `t1`'s `head_commit`, `t1` records `base_commit`, `head_commit`, `merge_commit`, `status: "review"`, and `removed`, and `t1`'s worktree and branch no longer exist.

#### Scenario: Merge conflict aborts cleanly and preserves task worktree
- **WHEN** `task_merge` encounters a git merge conflict against the slice branch
- **THEN** it aborts the merge leaving the slice worktree clean, releases the slice lock, preserves the task worktree and branch, and returns error `merge_conflict`.

#### Scenario: Refuse merging a dirty or empty task
- **WHEN** `task_merge` is called with uncommitted files in the task worktree or zero commits ahead of `base_commit`
- **THEN** it refuses with error `dirty` or `no_commits` without altering the slice branch or deleting the task worktree.

#### Scenario: Slice merge lock blocks concurrent task merge
- **WHEN** a fresh slice merge lock at `<state_dir>/slice-locks/<loop>--<slice>.lock` is held by task `t1`
- **THEN** `task_merge` for task `t2` refuses with error `lock_held` reporting `holder: "t1"`, `acquired`, and `lock`, while `status()` does not misreport it as a loop integration lock.

### Requirement: Safe cleanup of task worktrees
The gauntlet server SHALL provide `task_rm` (MCP and CLI `gauntlet task rm`) to remove task worktrees and branches only when clean and merged into the slice branch, reporting blockers under `kept`. `worktree_rm` SHALL keep any slice (and its linked integration worktree) that still has a dirty or unmerged task, and `status` SHALL list remaining task worktrees on disk as `leftover` on finished loops.

#### Scenario: Refuse deleting an unmerged task worktree
- **WHEN** `task_rm` is called on a task branch with commits not merged into the slice branch
- **THEN** the task worktree and branch are kept and reported under `kept` with blocker reason and unmerged commit SHAs.

#### Scenario: Slice worktree_rm refuses while an unmerged task exists and status flags leftover
- **WHEN** slice `auth` has an unmerged task `t1` on disk and `worktree_rm(loop)` and `status()` run
- **THEN** `worktree_rm` keeps slice `auth` (and any linked integration worktree) citing `tasks kept (t1)`, and `status` lists `auth/t1` in `worktrees` with `leftover: true` if the loop is finished.

### Requirement: Builder, orchestrator, and backward compatibility
`alpha.md` SHALL direct builders to execute tasks in dependency order (sequential by default) using `gauntlet task start`, `task update`, and `task merge`. `epsilon.md` SHALL direct orchestrators to initialize tasks via `task_plan` and update task statuses on review and merge. `gauntlet status` SHALL include `"tasks": {"total", "by_status", "slices"}` on loops that have tasks and omit `"tasks"` on legacy loops without tasks.

#### Scenario: Status includes task summary on tasked loop and omits it on legacy loop
- **WHEN** `status` runs with one loop containing `auth/t1` and one legacy loop with no `tasks`
- **THEN** the tasked loop entry includes `tasks` with `total`, `by_status`, and `slices`, and the legacy loop entry omits `tasks` without error.
