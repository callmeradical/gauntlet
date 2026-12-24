# Spec Delta: Optional Human Review Gate and Multi-Harness Parity

## Purpose

Defines the optional `.gauntlet.json` human review gate configuration, the fail-closed `review_check` server tool querying Factory Floor, orchestrator gate behavior without post-human adversarial review, and multi-harness tool parity.

## ADDED Requirements

### Requirement: Optional review configuration in .gauntlet.json
`config_read` SHALL accept an optional `review` object with fields `gate` (`"none"` or `"human"`, default `"none"`) and `factoryfloor_url` (non-empty `http://` or `https://` URL, default `"http://127.0.0.1:7420"`). Existing `.gauntlet.json` files without `review` SHALL remain valid and receive the defaults.

#### Scenario: Config without review block uses non-blocking default
- **WHEN** `config_read` reads a `.gauntlet.json` without a `review` key
- **THEN** it succeeds and returns `config.review == {"gate": "none", "factoryfloor_url": "http://127.0.0.1:7420"}`.

#### Scenario: Invalid review gate value rejected
- **WHEN** `config_read` reads a `.gauntlet.json` with `review.gate == "always"`
- **THEN** it fails with error `config_invalid` naming `review.gate`.

### Requirement: Fail-closed human review check tool
The gauntlet server SHALL provide `review_check` (MCP and CLI `gauntlet review check <loop> <slice>`). When `review.gate == "none"`, it SHALL skip remote calls (`allowed: true, status: "skipped"`). When `review.gate == "human"`, it SHALL query `<factoryfloor_url>/api/v1/reviews?loop=<loop>&slice=<slice>`, allow merges only when every slice task is approved and fresh, return blocking task details otherwise, and fail closed with `review_unavailable` on transport or parse errors.

#### Scenario: Gate disabled skips Factory Floor call
- **WHEN** `review_check` is called for a project with `review.gate == "none"`
- **THEN** it returns `allowed: true` and `status: "skipped"` without making any HTTP request.

#### Scenario: Gate enabled allows merge when all tasks are approved and fresh
- **WHEN** `review_check` queries Factory Floor and receives `{"status": "approved", "tasks": {...}}` where every task in the slice (or `"slice"` for a taskless slice) has `decision: "approved"` and `stale: false`
- **THEN** it returns `allowed: true`, `status: "approved"`, and `blocking: []`.

#### Scenario: Gate enabled blocks on change request, pending, stale, or omitted task
- **WHEN** `review_check` queries Factory Floor and a slice task is `changes_requested`, `pending`, `stale: true`, or omitted from `tasks`
- **THEN** it returns `allowed: false` listing each blocking task with `{task, decision, stale, note}`, using `"changes_requested"` precedence when any fresh change request is present and `"pending"` otherwise.

#### Scenario: Gate enabled fails closed on transport error or malformed response shape
- **WHEN** `review_check` runs with `review.gate == "human"` and Factory Floor is unreachable, returns non-200, or returns JSON missing required `status`/`tasks` fields (such as `{}` or `[]`)
- **THEN** it raises error `review_unavailable` rather than allowing the merge.

### Requirement: Orchestrator gate integration without post-human adversarial review
`epsilon.md` SHALL direct the orchestrator to run `review_check` before merging a `beta`-PASSed slice when `review.gate == "human"`, routing human change requests back to `alpha` (followed by the normal fresh `beta` review) and adding no extra post-human-approval adversarial review round.

#### Scenario: Epsilon checks review gate and avoids extra post-human review
- **WHEN** `epsilon.md` is inspected
- **THEN** it instructs `epsilon` to call `review_check` before merging when the human gate is enabled and does not add a post-human-approval adversarial review step.

### Requirement: Multi-harness tool parity
`epsilon.md` SHALL list all registered gauntlet server tools (including `task_plan`, `task_start`, `task_update`, `task_merge`, `task_rm`, and `review_check`) in its Claude Code `tools` list and `pi-tools` list. `eta.md` and `zeta.md` SHALL remain strictly read-only. Generated `plugins/gauntlet/pi-agents/` and `agy-plugins/gauntlet/` SHALL pass `--check` freshness validation.

#### Scenario: Harness generators and tool checks pass
- **WHEN** `scripts/build_pi_agents.py --check`, `scripts/build_agy_plugin.py --check`, and `tests/test_harness_tools.py` run
- **THEN** all checks exit 0 with zero stale files or tool mismatches.
