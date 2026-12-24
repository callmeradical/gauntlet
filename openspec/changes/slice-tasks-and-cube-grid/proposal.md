# Proposal

## Why

[006 · Slice task decomposition, task worktrees, and cube grid](../../../docs/prd/006-slice-tasks-and-cube-grid.md): vertical slices remain too coarse for fast human review, lack per-task branch/worktree isolation and clean diff boundaries, provide no live mid-slice progress updates, suffer from unserialized concurrent loop-state writes, and have no optional hook to gate slice merges on human review decisions from Factory Floor.

This change builds on settled decisions D1–D6 of PRD 006:
- **D1**: Slice-scoped task IDs resetting at `t1` per slice (`<slice>/t1`..`tN`).
- **D2**: Ephemeral worktree and branch per task, merged `--no-ff` into the slice branch and removed immediately after merge.
- **D3**: Tasks run sequentially by default; `delta` records task dependencies and a slice merge lock serializes concurrent task merges.
- **D4**: `alpha` updates live task state via the `gauntlet` CLI.
- **D5**: Optional per-project human review gate in `.gauntlet.json` (default non-blocking), querying Factory Floor's local API.
- **D6**: No post-human-approval adversarial critic pass.

## What Changes

- **Gauntlet server & CLI (`plugins/gauntlet/server/gauntlet.py`)**:
  - Add directory-fd `fcntl.flock` serialization around state load-modify-save (zero sidecar files) so concurrent processes cannot clobber slice or task updates.
  - Add 6 new tools (MCP + CLI): `task_plan`, `task_start`, `task_update`, `task_merge`, `task_rm`, and `review_check`.
  - Add isolated slice-level merge locks (`<state_dir>/slice-locks/<loop>--<slice>.lock`) used during `task_merge`.
  - Add optional `review` block (`gate`, `factoryfloor_url`) in `.gauntlet.json` validation (`config_read`), defaulting to `{"gate": "none", "factoryfloor_url": "http://127.0.0.1:7420"}`.
  - Include task summaries in `status` output while remaining backward compatible with legacy loops lacking `tasks`.
- **Agents & skills (`plugins/gauntlet/agents/*.md`, `plugins/gauntlet/skills/gauntlet-loop/`)**:
  - Update `delta.md` to decompose every slice into human-reviewable tasks `t1..tN` with titles, outcomes, files/seams, verification checks, and `depends_on`.
  - Update `alpha.md` to execute tasks in dependency order via `gauntlet task start` / `task update` / `task merge` on ephemeral task worktrees.
  - Update `epsilon.md` to record planned tasks via `task_plan`, reflect task states across rounds/merges, check `review_check` before merging a slice when `review.gate == "human"`, and expose all 15 server tools in `tools` and `pi-tools`.
  - Update `gamma.md` and `plugins/gauntlet/skills/gauntlet-loop/references/progress.html` to render a self-contained CSS-only cube grid grouped by slice with a reduced-motion-safe active pulse signifier and legacy slice fallback.
- **Generated harness outputs & tests**:
  - Regenerate `plugins/gauntlet/pi-agents/*.md` (`scripts/build_pi_agents.py`) and `agy-plugins/gauntlet/` (`scripts/build_agy_plugin.py`).
  - Add unit and integration tests covering task worktrees, `--no-ff` task merges, round-qualified task re-opening, slice merge locks, concurrent state locking, `review_check` (fail-closed), cube grid template rendering, and harness parity.

## Out of Scope

- Replacing vertical slices with horizontal task lists or running `beta` per individual task by default.
- Implementing the Factory Floor web service itself (specified in the `factoryfloor` repository).
- Adding a post-human-approval adversarial critic stage.
- Adding JavaScript or external assets to `progress.html`.

## Capabilities

### New Capabilities
- `slice-task-worktrees`: task decomposition in `delta`, ephemeral per-task branches and worktrees, `--no-ff` slice merges, slice merge locking, round-qualified re-opening, safe task cleanup, and serialized loop state updates.
- `cube-grid-progress`: self-contained CSS cube grid visualization in `progress.html` and `gamma` with active work signifiers and legacy fallback.
- `human-review-gate`: optional `.gauntlet.json` review gate configuration and fail-closed `review_check` tool querying Factory Floor before slice merges.

### Modified Capabilities
- `per-harness-agent-tools`: `epsilon`'s Claude Code, pi, and agy tool lists expand to include the 6 new server tools while keeping `eta` and `zeta` read-only.

## Impact

- Backward-compatible additive changes to `~/.local/state/gauntlet/<loop>.json` (still `schema: 1`; `tasks` optional on each slice) and `.gauntlet.json` (`review` optional).
- Existing loops, configs, and all 352 existing tests continue to pass without manual migration.
