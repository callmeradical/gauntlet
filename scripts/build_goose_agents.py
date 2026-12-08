#!/usr/bin/env python3
"""Generate the goose agent files from the Claude Code agent files.

Source: plugins/gauntlet/agents/*.md. Output: plugins/gauntlet/goose-agents/*.md.

goose reads agents from ~/.goose/agents/ (and .agents/agents, .claude/agents),
reads only `name` and `description` from the frontmatter, and enforces no
tool list. So each generated file:

- keeps `name` and `description`, drops `tools` and every `pi-*` key, and
  applies any `goose-<key>: value` override as `<key>: value`;
- rewrites `gauntlet:<role>` to `<role>`, the goose `delegate`/`load` source
  name, and the Claude Code-only wording (`SendMessage`, `${CLAUDE_PLUGIN_ROOT}`);
- gets a "Running in goose" section, derived from the source `tools:` list,
  that maps the role's agent and server tools onto goose and states the
  limits a tool list would have enforced (read-only roles).

goose subagents cannot start subagents, so epsilon runs in the main session
(`load(source: "epsilon")`) and alpha routes its design questions for zeta
through epsilon.

Usage: build_goose_agents.py [--src DIR] [--out DIR] [--check]
"""

import argparse
import glob
import os
import re
import sys
import textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "plugins", "gauntlet", "agents")
OUT = os.path.join(ROOT, "plugins", "gauntlet", "goose-agents")

# Where install.md links the plugin for goose.
PLUGIN_ROOT = "~/.agents/plugins/gauntlet"
KEEP = ("name", "description")
ROLE_REF = re.compile(r"gauntlet:(alpha|beta|gamma|delta|epsilon|eta|zeta)\b")
SERVER_TOOLS = (
    "loop_start", "loop_update", "loop_end", "worktree_new", "worktree_rm",
    "lock_acquire", "lock_release", "config_read", "status",
)


def key_of(line):
    if line[:1] in (" ", "\t") or ":" not in line:
        return None
    return line.split(":", 1)[0].strip()


def parse(text, name):
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"{name}: no frontmatter")
    end = lines.index("---", 1)
    fields = {}
    for line in lines[1:end]:
        key = key_of(line)
        if key is not None:
            fields[key] = line.split(":", 1)[1].strip()
    return fields, "\n".join(lines[end + 1:])


def rewrite(text):
    text = ROLE_REF.sub(r"\1", text)
    text = text.replace("(SendMessage)", "(`delegate` with `resume`)")
    text = text.replace("${CLAUDE_PLUGIN_ROOT}", PLUGIN_ROOT)
    return text


def goose_section(tools):
    """The "Running in goose" section for a role with this Claude Code tool list (None: all tools)."""
    out = [
        "## Running in goose",
        "",
        "These instructions are shared with other clients. In goose:",
        "",
        "- A role name such as `alpha` or `beta` is a goose agent source. Load a",
        "  skill with `load_skill`.",
        "- Tool names such as Read, Glob, Grep and Bash mean the goose",
        "  equivalents: `shell` (`cat`, `rg`, `find`), `tree` and `analyze` to",
        "  read, `write` and `edit` to change files.",
    ]
    if tools is not None:
        if "Write" not in tools and "Edit" not in tools:
            out += [
                "- goose does not restrict your tools, so hold yourself to read-only",
                "  work: do not create, edit, move or delete files.",
            ]
        if "Bash" not in tools:
            out += [
                "- Use the shell only to read (`cat`, `ls`, `grep`, `git log`, `git diff`,",
                "  `git show`). Run nothing that changes files, git state, or anything",
                "  else.",
            ]
    if tools is not None and "SendMessage" in tools:
        out += [
            "- Run in the main session, loaded with `load(source: \"epsilon\")`, not",
            "  as a delegate: goose subagents cannot start subagents, and you must.",
            "  If `delegate` is not among your tools, return the plan and the next",
            "  step to the caller.",
            "- Start a role with `delegate`, `source` set to the role name, and",
            "  `working_dir` set to the slice's worktree when it has one. Several",
            "  `delegate` calls in one turn run in parallel.",
            "- To send a follow-up (a HOLD gap, a zeta answer) to a delegate that",
            "  already finished, call `delegate` with `resume` set to its subagent ID",
            "  and the message in `instructions`.",
            "- alpha cannot start zeta in goose. When alpha ends its turn with a",
            "  `ZETA QUESTION` block, run a fresh `zeta` delegate with that question",
            "  and those paths only, then resume the same alpha with zeta's answer.",
            "- The gauntlet server tools come from the `gauntlet` extension, so",
            "  their names may carry a `gauntlet__` prefix:",
            *textwrap.wrap(", ".join(f"`{t}`" for t in SERVER_TOOLS) + ".", 72,
                           initial_indent="  ", subsequent_indent="  "),
            "  If the extension is not loaded, use the",
            "  `gauntlet` terminal command for the same steps (`gauntlet loop`,",
            "  `gauntlet worktree`, `gauntlet lock`, `gauntlet config`,",
            "  `gauntlet status`).",
            "- To hand yourself off, write the handoff, record it, and stop: tell",
            "  the user to start a new goose session that loads `epsilon` and says",
            "  \"Continue from handoff <path>\". Start builder and critic successors",
            "  yourself with `delegate`.",
        ]
    elif tools is not None and "Agent" in tools:
        out += [
            "- You run as a goose delegate and cannot start agents. To consult",
            "  `zeta`, finish your current step cleanly, then end your turn with a",
            "  block headed `ZETA QUESTION` that holds one design question and the",
            "  paths of the relevant files. The orchestrator runs zeta and resumes",
            "  you with its answer. Ask nothing else this way.",
        ]
    return "\n".join(out) + "\n"


def convert(text, name):
    fields, body = parse(text, name)
    meta = {k: fields[k] for k in KEEP if k in fields}
    for key, value in fields.items():
        if key.startswith("goose-"):
            meta[key[len("goose-"):]] = value
    tools = None
    if "tools" in fields:
        tools = [t.strip() for t in fields["tools"].split(",") if t.strip()]
    front = "\n".join(f"{k}: {rewrite(v)}" for k, v in meta.items())
    body = rewrite(body).lstrip("\n")
    return "---\n" + front + "\n---\n\n" + goose_section(tools) + "\n" + body


def build(src, out, check):
    expected = {}
    for path in sorted(glob.glob(os.path.join(src, "*.md"))):
        name = os.path.basename(path)
        with open(path, encoding="utf-8") as f:
            expected[name] = convert(f.read(), name)
    stale = []
    existing = {os.path.basename(p) for p in glob.glob(os.path.join(out, "*.md"))}
    for name in sorted(existing - set(expected)):
        stale.append(name)
        if not check:
            os.remove(os.path.join(out, name))
    for name, content in expected.items():
        target = os.path.join(out, name)
        current = None
        if os.path.exists(target):
            with open(target, encoding="utf-8") as f:
                current = f.read()
        if current != content:
            stale.append(name)
            if not check:
                os.makedirs(out, exist_ok=True)
                with open(target, "w", encoding="utf-8") as f:
                    f.write(content)
    if check and stale:
        print("stale goose agent files (run scripts/build_goose_agents.py): " + ", ".join(stale))
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--src", default=SRC)
    parser.add_argument("--out", default=OUT)
    parser.add_argument("--check", action="store_true", help="fail if the output is out of date; write nothing")
    args = parser.parse_args(argv)
    return build(args.src, args.out, args.check)


if __name__ == "__main__":
    sys.exit(main())
