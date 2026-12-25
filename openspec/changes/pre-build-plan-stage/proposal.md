# Proposal

## Why

[007 · Pre-build plan stage and durable gate status](../../../docs/prd/007-pre-build-plan-stage.md): `gauntlet:delta` currently runs inside `gauntlet:epsilon` only after a build loop starts, so operators cannot inspect the slice breakdown, `t1..tN` tasks, dependencies, or merge order before builders create worktrees. In addition, pre-flight `gauntlet:eta` gate verdicts are ephemeral, preventing companion floors like Factory Floor from showing pre-build Gate and Plan progress or previewing queued tasks.

This change builds on settled decisions D1–D3 of PRD 007:
- **D1**: Pre-flight spec gating (`gauntlet:eta`) runs before slicing (`PRD → OpenSpec → Gate → Plan → Build`).
- **D2**: The dedicated Plan stage runs `gauntlet:delta` to write a durable execution plan (`openspec/changes/<change>/plan.md`) for operator approval before `gauntlet:epsilon` builds.
- **D3**: Critic evaluation bars remain strictly outside the project workspace so builders never read them.

## What Changes

- **Gauntlet server & CLI (`plugins/gauntlet/server/gauntlet.py`)**:
  - Add 1 new tool (MCP + CLI): `gate_record` (`gauntlet gate record <repo> <change> <verdict> [--prd ...] [--gap ...]`), storing durable gate JSON under `<state_dir>/gates/<project>--<change>.json` (keeping top-level `state_dir()` clean).
  - Extend `task_plan` and `status()` (`_task_summary`) to validate, persist, and expose optional per-task `purpose` (defaulting to `title` when omitted).
- **Skills & Agents (`plugins/gauntlet/skills/`, `plugins/gauntlet/agents/`)**:
  - Update `intake/SKILL.md` to enforce `PRD → Grilling → OpenSpec → Gate (gauntlet:eta) → Plan (gauntlet:delta → plan.md) → Approval → Build (gauntlet:epsilon)`, record gate outcomes with `gate_record`, store critic bars in `~/.local/state/gauntlet/bars/<project>--<change>.md`, and require operator approval of `plan.md` before handoff.
  - Update `delta.md` to include a fenced ```` ```json gauntlet-plan ```` block inside `plan.md` alongside human-readable slice/task details and keep critic bars separate for `~/.local/state/gauntlet/bars/<project>--<change>.md`.
  - Update `epsilon.md` to add `gate_record` to `tools` and `pi-tools` (16 total server tools), record pre-flight `gauntlet:eta` verdicts via `gate_record`, and reuse an existing `openspec/changes/<change>/plan.md` directly (falling back to `gauntlet:delta` when absent).
  - Update `gauntlet-loop/SKILL.md` and `docs/reference.md` to document `gate_record` and pre-build `plan.md` reuse.
- **Generated harness files & tests**:
  - Regenerate `plugins/gauntlet/pi-agents/` and `agy-plugins/gauntlet/`.
  - Add `tests/test_gate_record.py` and update `tests/test_agents.py`, `tests/test_skills.py`, `tests/test_mcp.py`, and `tests/test_harness_tools.py`.

## Out of Scope

- Running `gauntlet:eta` after `gauntlet:delta`.
- Changing task worktree or human review gate rules from PRD 006.
- Implementing the Factory Floor Workflow Map UI (covered in the `factoryfloor` repository).

## Capabilities

### New Capabilities
- `pre-build-plan-and-gate`: durable `gate_record` tool, dedicated Plan stage in `intake` writing `plan.md` with structured `gauntlet-plan` JSON and out-of-workspace critic bars, and plan reuse in `epsilon`.

### Modified Capabilities
- `per-harness-agent-tools`: `epsilon` expands from 15 to 16 server tools (`gate_record`), keeping `eta` and `zeta` read-only across Claude Code, pi, and agy.

## Impact

Additive and backward compatible. Changes without `plan.md` continue using `gauntlet:delta` inside `gauntlet:epsilon`, and existing loop state files and tests stay valid.
