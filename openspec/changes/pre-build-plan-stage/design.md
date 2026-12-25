# Design: Pre-Build Plan Stage and Durable Gate Status

## Context

Gauntlet currently moves straight from `gauntlet:eta` (Step 4 Gate in `intake`) into `gauntlet:epsilon`, which invokes `gauntlet:delta` only after `loop_start`. This change introduces a dedicated **Plan** stage between Gate and Build, writes a durable execution plan (`openspec/changes/<change>/plan.md`) with a machine-readable slice/task block, keeps critic bars outside the workspace, and adds a durable `gate_record` server tool so companion floors like Factory Floor can track pre-build Gate and Plan progress.

## Decisions

### D1. Durable `gate_record` Tool (MCP + CLI)

- **Tool name:** `gate_record` (16th server tool in `plugins/gauntlet/server/gauntlet.py`).
- **MCP `inputSchema`:** required `["repo", "change", "verdict"]`; properties:
  - `repo` (`string`, required): path to project git repository (resolved via `main_worktree`).
  - `change` (`string`, required): OpenSpec change name (validated non-empty, no `/`, no `..`, matching `^[a-z0-9][a-z0-9._-]{0,63}$`; invalid -> `GauntletError("invalid_id", ..., kind="change")`).
  - `verdict` (`string`, required, enum `["PASS", "HOLD"]`; invalid -> `GauntletError("invalid_status", ...)`).
  - `prd` (`string`, optional): relative or absolute PRD path.
  - `gap` (`string`, optional): verbatim HOLD gap text; required non-whitespace when `verdict == "HOLD"` (missing/blank -> `GauntletError("invalid_gate", ...)`).
- **CLI:** `gauntlet gate record <repo> <change> <verdict> [--prd <path>] [--gap <text>]`.
- **Storage path:** `<state_dir>/gates/<project>--<change>.json` where `<project>` is `os.path.basename(main_worktree(repo))`. Storing gate records inside the `gates/` subdirectory keeps top-level `state_dir()` free of extra files, preserving `os.listdir(state_dir()) == ["<loop>.json"]` assertions across existing state tests.
- **Serialization:** Written atomically (temp file in `gates/` + `os.replace`) under `_state_guard()`.
- **Gate JSON schema:**
  ```json
  {
    "schema": 1,
    "project": "factoryfloor",
    "repo": "/home/lars/Work/factoryfloor",
    "change": "workflow-map-and-discovery",
    "prd": "docs/prd/002-workflow-map-and-discovery.md",
    "verdict": "PASS",
    "gap": null,
    "recorded_at": "2026-12-24T21:55:00-05:00"
  }
  ```
- **Returns:** The saved gate dict plus `"path"` (absolute path to the gate file).

### D2. Execution Plan Artifact (`openspec/changes/<change>/plan.md`) and Out-of-Workspace Bars

- During the intake **Plan** stage (after `gauntlet:eta` returns PASS and `gate_record` records `PASS`), intake invokes `gauntlet:delta` on the change.
- Intake writes the builder-safe execution plan (with NO critic bars) to `openspec/changes/<change>/plan.md`.
- Intake writes the critic bars outside the project workspace to `~/.local/state/gauntlet/bars/<project>--<change>.md` so `gauntlet:alpha` never has access to critic bars inside the repository.
- **`gauntlet-plan` machine-readable block:** `delta.md` instructs `gauntlet:delta` to name and describe every task (`t1..tN`) by the concrete purpose or functionality it delivers (never vague labels like "Task 1" or "Refactor helpers"), and to include one fenced JSON block tagged ```` ```json gauntlet-plan ```` inside `plan.md` summarizing slices and `t1..tN` tasks:
  ```json
  {
    "change": "workflow-map-and-discovery",
    "slices": [
      {
        "name": "tracer-discovery",
        "depends_on": [],
        "tasks": [
          {"id": "t1", "title": "Discover local factory projects", "purpose": "Scan workspace roots read-only for PRD, OpenSpec, Gauntlet, and Mandala markers", "depends_on": []},
          {"id": "t2", "title": "Preview planned tasks as queued cubes", "purpose": "Parse plan.md gauntlet-plan blocks into queued contribution-map units", "depends_on": ["t1"]}
        ]
      }
    ]
  }
  ```
- **`task_plan` and `status()` `purpose` contract:**
  - `purpose` on each `task_plan` item is optional (`None` or omitted). If supplied, it must be a non-empty, non-whitespace string (otherwise raises `GauntletError("invalid_task", ...)`).
  - For a new task, omitting `purpose` sets `purpose = title`. On re-plan, supplying `purpose` updates it; omitting `purpose` preserves any existing non-empty `purpose` (or defaults to `title` if none existed).
  - `_task_summary()` in `status()` includes `"purpose": tinfo.get("purpose") or tinfo.get("title") or tid` on every task entry inside `tasks.slices.<slice>` (including legacy task dicts that lack a `purpose` key), while continuing to omit the top-level `"tasks"` key on loops with no decomposed tasks.
- Operator reviews and approves `openspec/changes/<change>/plan.md` before handoff to `gauntlet:epsilon`.

### D3. Orchestrator (`epsilon.md`) Plan Reuse & Fallback

- `epsilon.md` Step 0 (Preconditions) re-runs `gauntlet:eta` and records its verdict (`PASS` or `HOLD` with gap) via `gate_record`.
- `epsilon.md` Step 1 (**Plan / Slice**):
  - If `openspec/changes/<change>/plan.md` AND `~/.local/state/gauntlet/bars/<project>--<change>.md` both exist: `gauntlet:epsilon` consumes both directly (registering slices via `loop_update` and `t1..tN` tasks via `task_plan`) without re-running `gauntlet:delta`.
  - If `openspec/changes/<change>/plan.md` exists BUT `~/.local/state/gauntlet/bars/<project>--<change>.md` is missing (e.g. another machine or cleared local state): `gauntlet:epsilon` invokes `gauntlet:delta` solely to regenerate the missing critic bars into `~/.local/state/gauntlet/bars/<project>--<change>.md` for the slices and tasks already locked in `plan.md`, without altering `plan.md`. `gauntlet:epsilon` never invents critic bars itself and never launches `gauntlet:beta` without bars.
  - If `openspec/changes/<change>/plan.md` does not exist (legacy change): `gauntlet:epsilon` runs `gauntlet:delta` as before, saving the builder-safe plan to `openspec/changes/<change>/slices.<loop>.md` and storing critic bars in `~/.local/state/gauntlet/bars/<project>--<change>.md`.

### D4. Multi-Harness Parity

- Add `mcp__plugin_gauntlet_gauntlet__gate_record` to `epsilon.md`'s `tools` list and `mcp:gauntlet/gate_record` to `pi-tools`.
- Keep `eta.md` and `zeta.md` strictly read-only.
- Regenerate `plugins/gauntlet/pi-agents/` (`scripts/build_pi_agents.py`) and `agy-plugins/gauntlet/` (`scripts/build_agy_plugin.py`) and verify `--check` passes.

## Risks & Mitigations

| Risk | Mitigation |
|---|---|
| `gate_record` creates files in `state_dir()` breaking legacy listdir tests | Store gate records in `<state_dir>/gates/` subdirectory, created only when `gate_record` is called. |
| `alpha` reads critic bars from `plan.md` | Critic bars are strictly excluded from `plan.md` and stored outside the repo under `~/.local/state/gauntlet/bars/`. |
| Existing skills tests fail on new CLI example or bare agent names | Keep all CLI examples valid for `build_parser()` and always prefix agent names with `gauntlet:` in skill/agent instructions. |

## Migration and Rollback Plan

Purely additive. Existing changes without `plan.md` fall back to slicing inside `gauntlet:epsilon`. Rollback is reverting the commit and optionally deleting `~/.local/state/gauntlet/gates/` and `~/.local/state/gauntlet/bars/`.
