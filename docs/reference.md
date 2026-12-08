# Reference

Back to the [README](../README.md).

## Contents

**Seven agents** (Claude Code only), installed as `gauntlet:<name>`:

| Agent | Role |
|---|---|
| `gauntlet:eta` | Audits the PRD and OpenSpec change together before slicing; returns PASS or HOLD with the single biggest gap. |
| `gauntlet:delta` | Slices an OpenSpec change into a tracer bullet plus vertical slices, each with a builder brief and a critic bar. |
| `gauntlet:alpha` | Builds one slice test-first in its own worktree. |
| `gauntlet:beta` | Reviews a slice with fresh context against its bar and returns PASS or HOLD. |
| `gauntlet:gamma` | Keeps the loop's progress page in the wiki. Reports facts and never judges. |
| `gauntlet:epsilon` | Orchestrates: runs delta, the alphas, the betas and gamma, then merges PASSed slices one at a time. |
| `gauntlet:zeta` | Answers alpha's design questions when alpha asks. It writes no code and never sees beta's bar. |

**Five skills** (Agent Skills format, used by both Claude Code and Agent Plugins clients):

| Skill | What it does |
|---|---|
| `intake` | Takes work from idea to a build-ready OpenSpec change: PRD, grilling, OpenSpec, gate. |
| `gauntlet-loop` | The loop itself, including the progress-page template in `references/progress.html`. |
| `handoff` | Writes a handoff document to `~/.local/state/gauntlet/handoffs/` so a fresh agent of the same role can continue. Adapted from `mattpocock/skills` `productivity/handoff`. |
| `tdd` | Test-driven development. Bundled from `mattpocock/skills` (see [Credits](../README.md#credits)). |
| `codebase-design` | Deep-module vocabulary for zeta. Bundled from `mattpocock/skills`. |

**The `gauntlet` server and CLI.** `plugins/gauntlet/server/gauntlet.py` is one Python file that uses only the standard library and git. Run with no arguments, it is the MCP stdio server, declared in `mcp.json` (Agent Plugins) and `.mcp.json` (Claude Code). Run with arguments, it is a terminal command that prints the same JSON the tools return. It has nine tools:

| Tool | Terminal command |
|---|---|
| `loop_start`, `loop_update`, `loop_end` | `gauntlet loop start <loop> --repo <path> --change <change>`, `gauntlet loop update <loop> ...`, `gauntlet loop end <loop> done\|stopped\|failed` |
| `worktree_new`, `worktree_rm` | `gauntlet worktree new <loop> <slice>`, `gauntlet worktree rm <loop> [<slice>]` |
| `lock_acquire`, `lock_release` | `gauntlet lock acquire <loop>`, `gauntlet lock release <loop>` |
| `config_read` | `gauntlet config <repo>` |
| `status` | `gauntlet status` |

`loop_update` also takes `handoff` (`--handoff <path>`): it appends `{path, at, slice?}` to the loop's `handoffs` list, so the loop state records every context handoff.

**Context handoffs.** Every agent definition and the `gauntlet-loop` skill carry a "Context handoffs" rule. At `handoff.context_threshold` (default 0.65) of its context, a role stops at a clean point (finishes or reverts the step, restores temporary mutations, kills its own hung processes), writes a handoff with the `handoff` skill, and hands over to a successor of the same role, prompted only with "Continue from handoff <path>". Builders, critics, delta, gamma and zeta report the path to epsilon, which launches the successor and records it with `loop_update`; epsilon starts its own successor and records its handoff the same way. A critic about to hand off reports "incomplete" plus the path, never a verdict from partial evidence, and its successor redoes every bar item whose evidence is not recorded. Each handoff is announced in the coordination channel, if any.

**Tool names per harness.** Each harness gets only its own tool names. Claude Code reads `plugins/gauntlet/agents/*.md`: `tools:` lists Claude Code names (`Read`, `Bash`, `Agent`, `mcp__plugin_gauntlet_gauntlet__*`, ...). The same files carry pi's list in `pi-tools:` (and pi-only settings such as `pi-async:`), which Claude Code ignores. pi-subagents reads the generated copies in `plugins/gauntlet/pi-agents/*.md`, where each `pi-<key>` replaces `<key>`. `scripts/build_pi_agents.py` writes them; `--check` fails when they are stale, and the tests run it. Edit only `agents/`, then run the script.

**goose.** goose reads only `name` and `description` from an agent file and enforces no tool list, and its subagents cannot start subagents. `scripts/build_goose_agents.py` writes `plugins/gauntlet/goose-agents/*.md` from `agents/`: it keeps `name` and `description` (plus any `goose-<key>` override as `<key>`), drops `tools` and the `pi-*` keys, rewrites `gauntlet:<role>` to `<role>` (the goose `delegate` and `load` source), replaces `SendMessage` with `delegate` and `resume` and `${CLAUDE_PLUGIN_ROOT}` with `~/.agents/plugins/gauntlet`, and adds a "Running in goose" section derived from the source `tools:` list. Roles without `Write` or `Edit` (beta, eta, zeta) are told not to change files, and roles without `Bash` (eta, zeta) to use the shell only to read. epsilon runs in the main session and starts every role with `delegate`; alpha, which can't start zeta in goose, ends its turn with a `ZETA QUESTION` that epsilon answers by running zeta and resuming alpha. `--check` fails when the copies are stale, and the tests run it.

| Agent | Claude Code `tools` | pi `tools` |
|---|---|---|
| alpha | `Read, Write, Edit, Bash, Glob, Grep, Skill, WebFetch, WebSearch, Agent` | `read, bash, edit, write, grep, find, ls, subagent` |
| beta | `Read, Bash, Glob, Grep, Skill, WebFetch, WebSearch` | `read, bash, grep, find, ls` |
| eta | `Read, Glob, Grep, Skill, WebFetch, WebSearch` | `read, grep, find, ls` |
| zeta | `Read, Glob, Grep, Skill` | `read, grep, find, ls` |
| epsilon | `Read, Write, Edit, Bash, Glob, Grep, Skill, Agent, SendMessage`, `mcp__plugin_gauntlet_gauntlet__<tool>` for each server tool | `read, bash, edit, write, grep, find, ls, subagent`, `mcp:gauntlet/<tool>` for each server tool, and `async: true` |
| gamma, delta | no `tools` line (all tools) | no `tools` line (pi's built-ins) |

eta and zeta stay read-only on both harnesses: no shell, edit, write or agent tools. On pi, `mcp:gauntlet/<tool>` asks pi-subagents for pi-mcp-adapter's direct tool, registered as `gauntlet_<tool>` (`gauntlet_loop_start`, ...), from the `gauntlet` server in `~/.pi/agent/mcp.json`. pi loads MCP tools only in background children, hence epsilon's `async: true`. Skills load through pi's skill catalog, so pi needs no `Skill` tool. A pi `subagents.agentOverrides.<name>.tools` setting replaces an agent's list.

Loop state and merge locks live in `~/.local/state/gauntlet/`, outside the plugin, so updates and every client share them.


## Layout

```
.claude-plugin/marketplace.json     Claude Code marketplace "gauntlet", source ./plugins/gauntlet
plugins/gauntlet/
  plugin.json, mcp.json             Agent Plugins 1.0.0
  .claude-plugin/plugin.json        Claude Code manifest
  .mcp.json                         Claude Code MCP config
  agents/                           the seven agents (Claude Code; source of truth)
  pi-agents/                        generated pi-subagents copies (scripts/build_pi_agents.py)
  goose-agents/                     generated goose copies (scripts/build_goose_agents.py)
  skills/                           the five skills
  server/gauntlet.py                MCP server and CLI
scripts/build_pi_agents.py          regenerates pi-agents/ from agents/ (--check: fail if stale)
scripts/build_goose_agents.py       regenerates goose-agents/ from agents/ (--check: fail if stale)
scripts/cutover.py                  switches a machine from loose copies to the plugin
examples/controltower.gauntlet.json ControlTower's project config
tests/                              python3 -m unittest discover -s tests
```
