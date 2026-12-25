# Tasks

## 1. Durable Gate Verdict Tool & Task Purpose Support
- [ ] 1.1 Implement `gate_record` (MCP tool + CLI `gauntlet gate record <repo> <change> <verdict> [--prd] [--gap]`) in `plugins/gauntlet/server/gauntlet.py` writing atomically to `<state_dir>/gates/<project>--<change>.json` under `_state_guard()`.
  - Verification: `tests/test_gate_record.py` verifies PASS recording, HOLD recording with verbatim gap, missing-gap `invalid_gate` refusal, invalid `change`/`verdict` refusals, CLI & MCP calls, and top-level `state_dir()` cleanliness.
- [ ] 1.2 Extend `task_plan` and `_task_summary()` (`status()`) in `plugins/gauntlet/server/gauntlet.py` to validate, persist, preserve on re-plan, and expose per-task `purpose` (defaulting/falling back to `title`).
  - Verification: `tests/test_tasks.py` verifies explicit `purpose`, omitted `purpose` defaulting to `title`, re-plan preservation, blank/non-string `invalid_task` refusal, and `status()` exposing `purpose` for both new and legacy tasks.

## 2. Intake, Delta, Epsilon, Skill & Docs Updates
- [ ] 2.1 Update `plugins/gauntlet/skills/intake/SKILL.md` with the dedicated Plan stage (`PRD → grilling → OpenSpec → Gate → Plan → approval → gauntlet`), `gate_record`, `openspec/changes/<change>/plan.md`, out-of-workspace `~/.local/state/gauntlet/bars/` storage, and operator plan approval before build.
  - Verification: `tests/test_skills.py` asserts intake stage ordering, `plan.md`, `bars/`, `gate_record`, valid CLI commands, and namespaced `gauntlet:` agent references.
- [ ] 2.2 Update `plugins/gauntlet/agents/delta.md`, `plugins/gauntlet/agents/epsilon.md`, `plugins/gauntlet/skills/gauntlet-loop/SKILL.md`, and `docs/reference.md` for the `json gauntlet-plan` block, `plan.md` reuse with fallback, and all 16 server tools on `epsilon`.
  - Verification: `tests/test_agents.py`, `tests/test_mcp.py`, `tests/test_skills.py`, and `tests/test_harness_tools.py` verify 16 server tools, `delta` JSON plan contract, `epsilon` plan reuse + `gate_record`, and read-only `eta`/`zeta`.

## 3. Harness Sync & Full Verification
- [ ] 3.1 Run `scripts/build_pi_agents.py` and `scripts/build_agy_plugin.py` and verify the full test suite.
  - Verification: `python3 scripts/build_pi_agents.py --check && python3 scripts/build_agy_plugin.py --check && python3 -m unittest discover -s tests` all exit 0.
