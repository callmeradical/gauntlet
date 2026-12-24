# 006 · Slice task decomposition, task worktrees, and cube grid

**Status:** Approved for OpenSpec · **Extends:** 001, 002, 003, 005 · **Drafted:** 2026-12-24

## Summary

Extends the gauntlet workflow so every vertical slice is further decomposed into small, human-reviewable tasks (`t1`, `t2`, ..., `tN`, scoped per slice). Each task builds on its own ephemeral branch and worktree, merges back into its slice branch with a preserved task boundary, reports live task progress into loop state, renders as a color-coded cube with an active work signifier in the progress page, and optionally gates slice merges on human task approval from an external review floor.

## Problem

- **Slices are still too large to review at one glance.** A single vertical slice can span storage, logic, API, and UI across dozens of files, making human review slow and error-prone.
- **No isolation or reviewable commit boundary per sub-task.** Inside a slice, builder commits vary in granularity and cannot easily be inspected or reverted one task at a time after a slice merges.
- **No live mid-slice visibility.** Loop state and progress pages only reflect whole-slice milestones, leaving operators blind to which piece of work is executing inside a running slice.
- **Concurrent state updates risk data loss.** Parallel builders and orchestrator events updating loop state without serialization can overwrite one another.
- **No optional human approval hook.** Operators cannot opt a project into pausing slice merges until a human reviews and approves each task.

## Goals

- Break every vertical slice into small, human-reviewable tasks (`t1..tN` per slice) with explicit dependencies.
- Isolate every task in its own ephemeral branch and worktree, merged into the slice branch with a clear diff boundary and cleaned up immediately after merge.
- Provide live task status updates and safe concurrent loop-state persistence.
- Visualize every task as a compact cube in a grid on the self-contained progress page, with a clear visual signifier when work is actively executing.
- Support an optional per-project human review gate before slice merges without adding redundant post-human adversarial review rounds.

## Non-goals

- Replacing vertical slices with horizontal task lists; vertical slices remain the primary parallel build and critic review unit.
- Running a separate fresh critic review round on every individual task by default; the critic still judges the complete slice against its bar.
- Adding a post-human-approval adversarial review stage.
- Embedding an interactive web server or JavaScript review UI inside the static progress page; interactive review lives in a dedicated companion floor.

## Users and scenarios

- *"When the slicer plans a change, each slice lists small tasks `t1` through `tN` with dependencies so I know every unit is small enough to review in a couple of minutes."*
- *"While a builder works on `auth/t3`, its cube pulses on the progress page and in my review floor; when `auth/t3` merges into the slice branch, its task worktree disappears cleanly and its exact diff stays inspectable."*
- *"If two tasks in a slice have no dependency on each other, the slice merge lock keeps their merges safe."*
- *"If a project turns on the human review gate, the orchestrator waits until every task in the slice is approved; if I request changes on `auth/t3`, the builder opens round 2 of `auth/t3` and the critic re-verifies the slice before merge."*
- *"Older loops that have no task breakdown still render and complete cleanly with one cube per slice."*

## Requirements

### Task decomposition

- **R1**: The slicing role decomposes each vertical slice (including the tracer) into an ordered list of tasks with slice-scoped identifiers starting at `t1` (`t1`, `t2`, ..., `tN`). Each task states a short title, a focused outcome, the files or seams it touches, its verification check, and its dependencies on earlier tasks in the same slice (or none).
- **R2**: Each task is scoped to one small, human-reviewable unit of work so an operator can review its diff independently.

### Ephemeral task branches, worktrees, and serialization

- **R3**: Starting a task creates an isolated task branch and ephemeral task worktree off the slice's current branch, linking the project's configured shared folders, and marks the task active in loop state.
- **R4**: Finishing a task merges the task branch into the slice branch using a non-fast-forward merge (preserving one clear diff boundary per task), records the task's base commit, head commit, and merge commit in loop state, and immediately removes the task worktree and task branch.
- **R5**: Task merges into a slice branch are serialized by a slice-level merge lock so concurrent tasks within a slice cannot race on the slice branch.
- **R6**: Re-opening a previously merged task (after a critic HOLD or human change request) increments the task's round counter and creates a new round-qualified task branch off the slice branch, preserving prior commits and keeping the same task identifier in the grid.
- **R7**: Task worktree removal refuses to remove any task worktree or branch with uncommitted changes or commits unmerged into its slice branch, reporting every blocker clearly.
- **R8**: Loop state updates are serialized across concurrent processes so parallel builders and orchestrator updates never overwrite each other's slice or task state.

### Builder and orchestrator execution

- **R9**: The builder executes a slice's tasks in dependency order (sequential by default), using the gauntlet command to start each task, update live task status (queued, building, review, hold, pass, merged, stopped), and merge each completed task into the slice branch.
- **R10**: The orchestrator initializes planned tasks into loop state after slicing and updates task/slice statuses across build, critic review, and merge phases.

### Cube grid visualization

- **R11**: The progress page displays a cube grid grouped by slice, where each task appears as a small color-coded cube labeled with its task identifier (`t1..tN`), showing a clear visual signifier when work is actively running (respecting reduced-motion preferences) and linking to the task's detail entry.
- **R12**: Loops with slices that have no decomposed tasks fall back cleanly to rendering one cube per slice.
- **R13**: The progress page remains self-contained (no scripts, no external fonts or images) and readable in both light and dark color schemes.

### Optional human approval gate

- **R14**: Project configuration accepts an optional human review setting that defaults to non-blocking. When configured to require human approval, the orchestrator queries the configured review service before merging a slice into the integration branch.
- **R15**: When the human approval gate is enabled, a slice merges only if every task in the slice is approved. Pending approvals, change requests (with reviewer notes), or an unreachable review service block the merge (fail closed) and report the exact task identifiers and reasons.
- **R16**: No post-human-approval adversarial critic pass is added; human change requests route back to the builder and then through the normal critic check before merge.

### Compatibility and harness parity

- **R17**: Existing loop state files without task records and existing project configurations without review settings remain valid with no manual migration.
- **R18**: All supported agent harnesses stay synchronized with updated role definitions and server tools, respecting per-harness tool lists and read-only role restrictions (per PRD 005).

## Settled decisions

- **D1 (2026-12-24)**: Task identifiers are slice-scoped and reset at `t1` per slice (`<slice>/t1`, `<slice>/t2`, ..., `<slice>/tN`).
- **D2 (2026-12-24)**: Tasks run inside an ephemeral worktree and branch per task, merged non-fast-forward into the slice branch and cleaned up immediately upon merge.
- **D3 (2026-12-24)**: Tasks inside a slice run sequentially by default; the slicer records task dependencies and a slice merge lock is built in so parallel intra-slice tasks are safely supported.
- **D4 (2026-12-24)**: Builders report live per-task status transitions using the gauntlet CLI as they start, update, and merge each task.
- **D5 (2026-12-24)**: Human review gating is configurable per project, defaulting to non-blocking, with an opt-in pre-merge approval gate backed by a local review service API.
- **D6 (2026-12-24)**: No post-human-review adversarial critic pass is added; existing builder-then-critic review covers initial builds and change-request rebuilds.

## Superseded decisions

None. Extends PRDs 001, 002, 003, and 005 without contradicting active settled decisions.

## Open questions

None. All design trade-offs were decided during intake on 2026-12-24 (D1–D6).
