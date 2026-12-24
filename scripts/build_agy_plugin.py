#!/usr/bin/env python3
"""Generate the Antigravity (agy) plugin package from plugins/gauntlet/.

Source: plugins/gauntlet/. Claude Code reads `agents/*.md` (`tools:` holds
Claude Code names). Output: agy-plugins/gauntlet/, where each `agy-<key>`
replaces `<key>` (stripping `pi-*` and `agy-*` keys), skills/server/manifests
are mirrored, and `mcp_config.json` is emitted alongside `mcp.json`.

Usage: build_agy_plugin.py [--src DIR] [--out DIR] [--check]
"""

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "plugins", "gauntlet")
OUT = os.path.join(ROOT, "agy-plugins", "gauntlet")

SKIP_DIRS = {"__pycache__", ".claude-plugin", "pi-agents"}
SKIP_FILES = {".mcp.json"}


def key_of(line):
    if line[:1] in (" ", "\t") or ":" not in line:
        return None
    return line.split(":", 1)[0].strip()


def convert_agent(text, name):
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"{name}: no frontmatter")
    end = lines.index("---", 1)
    front = lines[1:end]
    overrides = {}
    for line in front:
        key = key_of(line)
        if key and key.startswith("agy-"):
            overrides[key[4:]] = line.split(":", 1)[1].strip()
    result, skipping = [], False
    for line in front:
        key = key_of(line)
        if key is not None:
            skipping = key.startswith("pi-") or key.startswith("agy-") or key in overrides
            if key in overrides:
                result.append(f"{key}: {overrides.pop(key)}")
                continue
        if not skipping:
            result.append(line)
    for line in front:
        key = key_of(line)
        if key and key.startswith("agy-") and key[4:] in overrides:
            result.append(f"{key[4:]}: {overrides.pop(key[4:])}")
    body = "\n".join(lines[end + 1:])
    return "---\n" + "\n".join(result) + "\n---\n" + body


def render_mcp_config(mcp_json_bytes):
    data = json.loads(mcp_json_bytes.decode("utf-8"))
    servers = {}
    for name, cfg in data.get("mcpServers", {}).items():
        entry = {k: v for k, v in cfg.items() if k != "type"}
        servers[name] = entry
    return (json.dumps({"mcpServers": servers}, indent=2) + "\n").encode("utf-8")


def collect_expected(src):
    expected = {}
    for dirpath, dirnames, filenames in os.walk(src):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        rel_dir = os.path.relpath(dirpath, src)
        for fname in sorted(filenames):
            if rel_dir == "." and fname in SKIP_FILES:
                continue
            if fname.endswith(".pyc"):
                continue
            src_path = os.path.join(dirpath, fname)
            rel_path = fname if rel_dir == "." else os.path.join(rel_dir, fname)
            with open(src_path, "rb") as f:
                raw = f.read()
            if rel_dir == "agents" and fname.endswith(".md"):
                expected[rel_path] = convert_agent(raw.decode("utf-8"), fname).encode("utf-8")
            else:
                expected[rel_path] = raw
    if "mcp.json" in expected:
        expected["mcp_config.json"] = render_mcp_config(expected["mcp.json"])
    return expected


def collect_existing(out):
    existing = set()
    if not os.path.isdir(out):
        return existing
    for dirpath, dirnames, filenames in os.walk(out):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        rel_dir = os.path.relpath(dirpath, out)
        for fname in filenames:
            if fname.endswith(".pyc"):
                continue
            existing.add(fname if rel_dir == "." else os.path.join(rel_dir, fname))
    return existing


def build(src, out, check):
    expected = collect_expected(src)
    existing = collect_existing(out)
    stale = []
    for rel in sorted(existing - set(expected)):
        stale.append(rel)
        if not check:
            os.remove(os.path.join(out, rel))
    for rel, content in sorted(expected.items()):
        target = os.path.join(out, rel)
        current = None
        if os.path.isfile(target):
            with open(target, "rb") as f:
                current = f.read()
        if current != content:
            stale.append(rel)
            if not check:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "wb") as f:
                    f.write(content)
                src_file = os.path.join(src, rel)
                if os.path.isfile(src_file) and os.access(src_file, os.X_OK):
                    os.chmod(target, os.stat(src_file).st_mode)
    if check and stale:
        print("stale agy plugin files (run scripts/build_agy_plugin.py): " + ", ".join(stale))
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--src", default=SRC)
    parser.add_argument("--out", default=OUT)
    parser.add_argument("--check", action="store_true", help="fail if output is out of date; write nothing")
    args = parser.parse_args(argv)
    return build(args.src, args.out, args.check)


if __name__ == "__main__":
    sys.exit(main())
