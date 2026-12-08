# Install and update

Back to the [README](../README.md).

## Requirements

On every machine:

- Claude Code
- Python 3.9 or later, available as `python3` on the PATH. Claude Code starts the server with `python3`.
- git, plus `gh` if you use it for GitHub access
- The skills that `intake` calls but the plugin doesn't bundle: `write-a-prd`, `grilling` and `prd-to-spec`

The plugin bundles five skills: `intake`, `gauntlet-loop`, `handoff`, `tdd` and `codebase-design`. `handoff` writes context handoffs to `~/.local/state/gauntlet/handoffs/`, beside the loop state; nothing to install. If you have a loose `handoff` skill (for example in `~/.agents/skills/handoff`), the plugin's copy works beside it.

## Install on a machine

Do this Mac first, then your other machines, Linux included. The steps are the same on each machine; nothing is platform-specific.

### 1. GitHub access

The repo is public, so installing and updating need no GitHub credentials. Only pushing changes does: sign in as `callmeradical` with `gh auth login`, then `gh auth setup-git`, so plain `git` over HTTPS uses gh's credentials.

### 2. A dedicated clone at `~/Dev/gauntlet`

The terminal command and the cutover's symlinks point into this clone, so keep it at this path and pull it whenever you update the plugin.

```sh
git clone https://github.com/callmeradical/gauntlet.git ~/Dev/gauntlet
# or, with SSH:
git clone git@github.com:callmeradical/gauntlet.git ~/Dev/gauntlet
```

On this Mac the repo is already at `~/Dev/gauntlet`, so skip the clone.

### 3. Add the marketplace and install the plugin in Claude Code

In Claude Code:

```
/plugin marketplace add callmeradical/gauntlet
/plugin install gauntlet@gauntlet
```

If you set up SSH access, add the marketplace with `/plugin marketplace add git@github.com:callmeradical/gauntlet.git` instead. Either way the marketplace is named `gauntlet` (from `.claude-plugin/marketplace.json`), so the plugin is `gauntlet@gauntlet`.

Restart Claude Code. `/agents` should list the six `gauntlet:` agents, and `/mcp` should show the `gauntlet` server.

### 4. Put `gauntlet` on the terminal PATH

```sh
mkdir -p ~/.local/bin
ln -s ~/Dev/gauntlet/plugins/gauntlet/server/gauntlet.py ~/.local/bin/gauntlet
gauntlet status
```

`~/.local/bin` must be on your PATH. On Linux, many distributions add it at login only if the folder already existed, so log in again after creating it. On a machine with no loops, `gauntlet status` prints:

```
{
  "loops": []
}
```

### 5. Cut over from the loose copies

Before the plugin, the gauntlet lived in loose files: agents in `~/.claude/agents/`, skills linked into `~/.claude/skills/`, and copies for other tools in `~/.augy/skills/` and `~/.agents/agents/`. The loose Claude Code copies take precedence over the plugin's, so they have to go. The cutover:

- removes `~/.claude/agents/{alpha,beta,gamma,delta,epsilon}.md` and the `~/.claude/skills/{intake,gauntlet-loop}` links
- replaces `~/.augy/skills/{intake,gauntlet-loop}` and `~/.agents/agents/{alpha,beta,gamma,delta,epsilon}.md` with symlinks into `~/Dev/gauntlet/plugins/gauntlet/`
- first backs up everything it changes to `~/.local/state/gauntlet/cutover-<timestamp>/`, with a manifest

Run it only while no loop is running. It refuses, changing nothing, while `gauntlet status` shows any loop with `"status": "running"`, and it names those loops. It also refuses if a link target is missing from the clone. It skips targets that don't exist, and a second run changes nothing.

```sh
gauntlet status                                     # confirm no loop is running
python3 ~/Dev/gauntlet/scripts/cutover.py --dry-run # print the plan; writes nothing
python3 ~/Dev/gauntlet/scripts/cutover.py           # back up, remove, relink
```

To undo it, pass the backup folder it reported:

```sh
python3 ~/Dev/gauntlet/scripts/cutover.py --rollback ~/.local/state/gauntlet/cutover-<timestamp>
```

The rollback restores every file and link from the manifest. To go back completely, also run `/plugin uninstall gauntlet@gauntlet` in Claude Code.

The cutover leaves the loose `~/.claude/skills/tdd` and `~/.claude/skills/codebase-design` links alone. The plugin bundles its own copies of both skills, and those links keep working beside them. Remove the links yourself if you want only the plugin's copies.

### Per machine

- **This Mac:** the repo is already at `~/Dev/gauntlet`, and the loose copies exist, so all five steps apply. Run the cutover only when `gauntlet status` shows no running loop.
- **A Linux machine:** steps 1 to 5. Check that `python3` is 3.9 or later and that `~/.local/bin` is on the PATH. The cutover skips any loose copies the machine doesn't have.
- **Any other machine:** steps 1 to 5, as above.

### 6. pi (optional)

pi-subagents reads agents from `~/.pi/agent/agents/`. Link the generated pi copies, not `agents/`: the files in `agents/` list Claude Code tool names, which pi rejects ("requested unavailable child tools").

```sh
mkdir -p ~/.pi/agent/agents
for f in ~/Dev/gauntlet/plugins/gauntlet/pi-agents/*.md; do ln -sf "$f" ~/.pi/agent/agents/; done
```

epsilon's gauntlet tools come from pi-mcp-adapter: add the server to `~/.pi/agent/mcp.json` as `"gauntlet": {"command": "<home>/.local/bin/gauntlet"}` and restart pi. A `subagents.agentOverrides.<name>.tools` entry in pi's `settings.json` replaces the agent's list, so remove any you no longer need.

### 7. goose (optional)

goose gets the skills from the plugin, the agents from generated copies, and the server as an extension. Do this after the cutover, if you run it.

**Skills.** `goose plugin install` can't read this repo: it looks for the plugin at the repo root, and here it sits in `plugins/gauntlet/` behind a marketplace. Link the clone into goose's plugin folder and register it:

```sh
mkdir -p ~/.agents/plugins
ln -sfn ~/Dev/gauntlet/plugins/gauntlet ~/.agents/plugins/gauntlet
```

```yaml
# ~/.config/goose/config.yaml
plugins:
  /Users/<you>/.agents/plugins/gauntlet:
    enabled: true
```

`goose skills list` should then show the five skills with a location under `~/.agents/plugins/gauntlet/skills/`. A loose skill with the same name (for example `~/.claude/skills/handoff`) takes precedence over the plugin's, so remove any you want the plugin to own.

**Agents.** goose reads agents from `~/.goose/agents/`, `~/.agents/agents/` and `~/.claude/agents/`, and on a name clash `~/.goose/agents/` wins. Point `~/.goose/agents` at the generated goose copies, not `agents/`: the files in `agents/` call each other `gauntlet:<role>` and use Claude Code tools (`Agent`, `SendMessage`) that goose doesn't have. goose skips agent files that are symlinks, so link the folder, not the files:

```sh
ln -sfn ~/Dev/gauntlet/plugins/gauntlet/goose-agents ~/.goose/agents
```

If `~/.goose/agents` already holds agents of your own, copy the seven files in instead (`cp ~/Dev/gauntlet/plugins/gauntlet/goose-agents/*.md ~/.goose/agents/`) and copy them again after each update.

**Server.** Add the gauntlet server as a goose extension so epsilon gets `loop_start`, `worktree_new` and the rest. This uses the terminal command from step 4:

```yaml
# ~/.config/goose/config.yaml
extensions:
  gauntlet:
    enabled: true
    type: stdio
    name: gauntlet
    description: Gauntlet loops, worktrees, merge locks and status
    cmd: /Users/<you>/.local/bin/gauntlet
    args: []
    envs: {}
    timeout: 300
```

Restart goose. `load()` lists the seven agents; goose caches the list, so a running session may show the old one until it rescans.

**Running a loop in goose.** goose subagents can't start subagents, so epsilon runs in your main session rather than as a delegate:

```
Load the epsilon agent and build openspec change add-export as loop export, integrating into main.
```

epsilon then starts delta, alpha, beta, gamma and eta with `delegate`. alpha can't start zeta itself, so it ends its turn with a `ZETA QUESTION`; epsilon runs zeta and resumes alpha with the answer. goose enforces no per-agent tool list, so beta, eta and zeta carry their read-only limits as instructions. When epsilon hands off, it stops and asks you to start a new goose session that loads `epsilon` and continues from the handoff.

## Updating

Update only while no loop is running. A loop should end on the definitions it started with, so check first:

```sh
gauntlet status | grep '"status": "running"'   # no output means no loop is running
```

Then update the clone and the plugin together:

```sh
git -C ~/Dev/gauntlet pull --ff-only
```

In Claude Code, run `/plugin marketplace update gauntlet`, update `gauntlet@gauntlet` from the `/plugin` menu, and restart Claude Code. The clone matters too: the terminal command and the symlinks in `~/.augy`, `~/.agents`, `~/.goose/agents` and `~/.pi/agent/agents` read from it. Run `/reload` in pi, or restart it, to pick up changed agents; restart goose.
