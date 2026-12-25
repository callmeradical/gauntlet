# Spec Delta: Pre-Build Plan Stage and Durable Gate Status

## Purpose

Defines the durable `gate_record` tool, the dedicated intake Plan stage writing `openspec/changes/<change>/plan.md` with structured `gauntlet-plan` JSON and out-of-workspace critic bars, orchestrator plan reuse, and multi-harness parity.

## ADDED Requirements

### Requirement: Durable gate verdict recording tool
The gauntlet server SHALL provide `gate_record` (MCP and CLI `gauntlet gate record <repo> <change> <verdict> [--prd] [--gap]`) validating `verdict` (`PASS` or `HOLD`), requiring non-empty `gap` when `verdict == "HOLD"` (`invalid_gate`), validating `change` (`invalid_id`), and writing atomically under `<state_dir>/gates/<project>--<change>.json` without polluting top-level `state_dir()`.

#### Scenario: Record PASS gate verdict durably
- **WHEN** `gate_record` is called for a git repo and change `workflow-map` with `verdict: "PASS"` and `prd: "docs/prd/002.md"`
- **THEN** `<state_dir>/gates/<project>--workflow-map.json` is written atomically with `schema: 1`, `project`, `repo`, `change`, `prd`, `verdict: "PASS"`, `gap: null`, and `recorded_at`, and top-level `state_dir()` contains no extra loop files.

#### Scenario: Record HOLD gate verdict and reject missing gap
- **WHEN** `gate_record` is called with `verdict: "HOLD"` and a gap message, it writes `verdict: "HOLD"` with verbatim `gap`; when `gap` is omitted or blank, it fails with error `invalid_gate`.
- **THEN** valid HOLD verdicts persist verbatim and empty-gap HOLD calls are rejected without writing.

#### Scenario: Reject invalid change name or invalid verdict
- **WHEN** `gate_record` is called with `change: "../bad"` or `verdict: "MAYBE"`
- **THEN** it fails with `invalid_id` (`kind: "change"`) or `invalid_status` respectively.

### Requirement: Dedicated Plan stage in intake with out-of-workspace critic bars
`plugins/gauntlet/skills/intake/SKILL.md` SHALL define the ordered pipeline `PRD → grilling → OpenSpec → Gate → Plan → approval → gauntlet`, instruct recording `gauntlet:eta`'s verdict via `gate_record`, run `gauntlet:delta` after Gate PASS to write `openspec/changes/<change>/plan.md` without critic bars, store critic bars at `~/.local/state/gauntlet/bars/<project>--<change>.md`, and require operator approval of `plan.md` before handing off to `gauntlet:epsilon`.

#### Scenario: Intake skill defines Gate before Plan and operator plan approval
- **WHEN** `plugins/gauntlet/skills/intake/SKILL.md` is inspected
- **THEN** it orders `gauntlet:eta` Gate before `gauntlet:delta` Plan, writes `plan.md` without critic bars, places critic bars in `~/.local/state/gauntlet/bars/`, references `gate_record`, and requires operator approval of the plan before build handoff.

### Requirement: Machine-readable plan summary with task purpose from delta
`delta.md` SHALL require describing every task (`t1..tN`) by its delivered purpose, emitting a fenced ```` ```json gauntlet-plan ```` block (`id`, `title`, `purpose`, `depends_on`), and keeping critic bars in `~/.local/state/gauntlet/bars/`. `task_plan` SHALL validate and persist optional `purpose` (defaulting to `title` on create, preserving on re-plan), and `status()` SHALL expose `purpose` with `title` fallback.

#### Scenario: Delta definition requires purpose-driven gauntlet-plan JSON and task_plan/status handle purpose
- **WHEN** `delta.md` is inspected and `task_plan` is called with `t1` (explicit `purpose`) and `t2` (omitted `purpose`), then re-planned without `purpose` on `t1`
- **THEN** `t1` preserves its explicit `purpose`, `t2` defaults `purpose` to `title`, `status()` reports `purpose` on both tasks (falling back to `title` for legacy tasks lacking `purpose`), and blank or non-string `purpose` fails with `invalid_task`.

### Requirement: Orchestrator plan reuse, fallback, and multi-harness parity
`epsilon.md` SHALL list all 16 server tools (`gate_record` included) on Claude Code and pi, record pre-flight `gauntlet:eta` verdicts via `gate_record`, reuse `plan.md` + `~/.local/state/gauntlet/bars/<project>--<change>.md` directly when both exist, regenerate missing bars via `gauntlet:delta` without altering `plan.md` when bars are absent, fall back to full slicing when `plan.md` is absent, keep `eta`/`zeta` read-only, and pass harness `--check` scripts.

#### Scenario: Epsilon reuses plan.md, regenerates missing bars, falls back when absent, and stays in harness parity
- **WHEN** `epsilon.md`, `gauntlet-loop/SKILL.md`, and harness generator checks are inspected
- **THEN** `epsilon.md` includes `gate_record` on all harnesses, consumes `plan.md` + bars when both exist, invokes `gauntlet:delta` to regenerate missing out-of-workspace bars without changing `plan.md`, falls back to `gauntlet:delta` when `plan.md` is absent, `gauntlet-loop/SKILL.md` names all 16 tools, and both `--check` scripts exit 0.
