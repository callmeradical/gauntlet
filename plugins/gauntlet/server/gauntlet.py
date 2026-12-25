#!/usr/bin/env python3
"""gauntlet: loop state, worktrees, merge locks and status for the gauntlet.

Run with no arguments to serve MCP over stdio; run with arguments for the CLI
(`gauntlet status`, `gauntlet loop start ...`). Python 3.9+ standard library and git only.
"""

import argparse
import contextlib
import datetime
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

VERSION = "0.1.0"


# ============================================================================
# core
# ============================================================================


class GauntletError(Exception):
    """A refusal or failure reported to the caller as {"error": code, "message", ...details}."""

    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def to_dict(self):
        result = {"error": self.code, "message": self.message}
        result.update(self.details)
        return result


SCHEMA = 1
ID_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
ID_MAX = 24
CHANGE_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
TASK_ID_PATTERN = re.compile(r"^t[1-9][0-9]*$")
TASK_STATUSES = ("queued", "building", "review", "hold", "pass", "merged", "stopped")
END_STATUSES = ("done", "stopped", "failed")
SLICE_FIELDS = ("worktree", "branch", "status", "round", "commit", "verdict")
REVIEW_DEFAULTS = {"gate": "none", "factoryfloor_url": "http://127.0.0.1:7420"}
REVIEW_GATES = ("none", "human")
REVIEW_STATUSES = ("approved", "pending", "changes_requested")
GATE_VERDICTS = ("PASS", "HOLD")

_DIR_LOCK_DEPTH = 0


@contextlib.contextmanager
def _dir_guard():
    """Re-entrant exclusive flock on state_dir() fd; serializes state writes and locks with zero sidecar files."""
    global _DIR_LOCK_DEPTH
    if _DIR_LOCK_DEPTH > 0:
        _DIR_LOCK_DEPTH += 1
        try:
            yield
        finally:
            _DIR_LOCK_DEPTH -= 1
        return
    folder = state_dir()
    os.makedirs(folder, exist_ok=True)
    fd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _DIR_LOCK_DEPTH = 1
        try:
            yield
        finally:
            _DIR_LOCK_DEPTH = 0
    finally:
        os.close(fd)


_state_guard = _dir_guard


def validate_task_id(value):
    """Slice-scoped task ids match ^t[1-9][0-9]*$ (e.g. t1, t2, t100)."""
    if not isinstance(value, str) or not TASK_ID_PATTERN.fullmatch(value):
        raise GauntletError(
            "invalid_id",
            "task id %r must match t1..tN (^t[1-9][0-9]*$)" % (value,),
            kind="task",
        )
    return value


def now_iso():
    """Local time with its UTC offset, to the second."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def validate_id(value, kind="loop"):
    """Loop and slice ids are kebab-case, at most 24 characters."""
    if not isinstance(value, str) or len(value) > ID_MAX or not ID_PATTERN.fullmatch(value):
        raise GauntletError(
            "invalid_id",
            "%s id %r must be kebab-case (a-z, 0-9, single hyphens), at most %d characters" % (kind, value, ID_MAX),
            kind=kind,
        )
    return value


def run_git(cwd, *args):
    """Run git in cwd; return stripped stdout or raise git_failed."""
    command = ["git", "-C", cwd, *args]
    try:
        proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    except OSError as exc:
        raise GauntletError("git_failed", "could not run git: %s" % exc, command=command)
    if proc.returncode != 0:
        raise GauntletError(
            "git_failed",
            "git %s failed in %s: %s" % (" ".join(args), cwd, proc.stderr.strip()),
            command=command,
            stderr=proc.stderr.strip(),
        )
    return proc.stdout.strip()


def main_worktree(path):
    """Absolute path of the main worktree of the repo containing `path`."""
    common = run_git(path, "rev-parse", "--git-common-dir")
    return os.path.dirname(os.path.realpath(os.path.join(path, common)))


def state_dir():
    """$HOME/.local/state/gauntlet, read from the environment on every call."""
    return os.path.join(os.environ.get("HOME") or os.path.expanduser("~"), ".local", "state", "gauntlet")


def _state_path(loop):
    return os.path.join(state_dir(), validate_id(loop) + ".json")


LOOP_KEYS = ("loop", "loop_id", "status")


def _as_loop(name, data):
    """The state dict if `data` is a loop file's content, else None (amendment Q4a).

    A loop file holds a JSON object with a `loop`, `loop_id` or `status` key. Its id is `loop`,
    else `loop_id`, else the file name without `.json`; the id is set as `loop` in the returned dict.
    """
    if not isinstance(data, dict) or not any(key in data for key in LOOP_KEYS):
        return None
    for key in ("loop", "loop_id"):
        if isinstance(data.get(key), str) and data[key]:
            data["loop"] = data[key]
            break
    else:
        data["loop"] = name
    return data


def load_loop(loop):
    """The loop's state dict (legacy files included); unknown_loop, with a reason, if there is none."""
    path = _state_path(loop)

    def unknown(reason):
        return GauntletError("unknown_loop", "no loop %r in %s: %s" % (loop, state_dir(), reason), loop=loop, reason=reason)

    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise unknown("no state file")
    except (OSError, ValueError) as exc:
        raise unknown("%s is unreadable or not valid JSON: %s" % (path, exc))
    state = _as_loop(loop, data)
    if state is None:
        raise unknown("%s is not a loop file (needs an object with a loop, loop_id or status key)" % path)
    return state


def save_loop(state):
    """Stamp `updated` and write the state atomically (temp file in the same dir, then os.replace)."""
    path = _state_path(state["loop"])
    state["updated"] = now_iso()
    text = json.dumps(state, indent=2) + "\n"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix="." + state["loop"] + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    return state


def list_loops():
    """Every loop in the state dir: top-level *.json loop files (see _as_loop); others are skipped."""
    folder = state_dir()
    try:
        names = sorted(os.listdir(folder))
    except FileNotFoundError:
        return []
    loops = []
    for name in names:
        path = os.path.join(folder, name)
        if not name.endswith(".json") or not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        state = _as_loop(name[: -len(".json")], data)
        if state is not None:
            loops.append(state)
    return loops


def running_loops():
    return [state for state in list_loops() if state.get("status") == "running"]


def _same_repo_key(path):
    try:
        return main_worktree(path)
    except GauntletError:
        return os.path.realpath(path)


def loop_start(loop, repo, change, integration_branch=None):
    """Register a running loop; refuse duplicate ids and the same change in the same main repo."""
    validate_id(loop)
    repo = os.path.realpath(run_git(repo, "rev-parse", "--show-toplevel"))
    config = config_read(repo)["config"]
    key = _same_repo_key(repo)
    with _state_guard():
        running = running_loops()
        for other in running:
            if other["loop"] == loop:
                raise GauntletError("duplicate_loop", "loop %r is already running" % loop, running=loop)
        for other in running:
            other_repo = other.get("repo") or other.get("integration_worktree")
            if other.get("change") == change and other_repo and _same_repo_key(other_repo) == key:
                raise GauntletError(
                    "duplicate_loop",
                    "loop %r is already running change %r in this repo" % (other["loop"], change),
                    running=other["loop"],
                )
        started = now_iso()
        return save_loop(
            {
                "schema": SCHEMA,
                "loop": loop,
                "repo": repo,
                "change": change,
                "integration_branch": integration_branch or config["integration_branch"],
                "integration_worktree": repo,
                "phase": "start",
                "status": "running",
                "started": started,
                "updated": started,
                "ended": None,
                "slices": {},
            }
        )


def loop_update(
    loop,
    phase=None,
    slice=None,
    worktree=None,
    branch=None,
    status=None,
    round=None,
    commit=None,
    verdict=None,
    handoff=None,
):
    """Record the loop's phase, one slice's fields and/or a handoff; unknown keys are preserved.

    A handoff appends {path, at[, slice]} to the loop's `handoffs` list.
    """
    values = dict(worktree=worktree, branch=branch, status=status, round=round, commit=commit, verdict=verdict)
    given = {key: values[key] for key in SLICE_FIELDS if values[key] is not None}
    if slice is not None or given:
        validate_id(slice, "slice")
    with _state_guard():
        state = load_loop(loop)
        if slice is not None or given:
            state.setdefault("slices", {}).setdefault(slice, {}).update(given)
        if phase is not None:
            state["phase"] = phase
        if handoff is not None:
            entry = {"path": handoff, "at": now_iso()}
            if slice is not None:
                entry["slice"] = slice
            state.setdefault("handoffs", []).append(entry)
        return save_loop(state)


def loop_end(loop, status):
    """Mark the loop done, stopped or failed and record when it ended."""
    if status not in END_STATUSES:
        raise GauntletError(
            "invalid_id",
            "end status %r must be one of %s" % (status, ", ".join(END_STATUSES)),
            kind="status",
            allowed=list(END_STATUSES),
        )
    with _state_guard():
        state = load_loop(loop)
        state["status"] = status
        state["ended"] = now_iso()
        return save_loop(state)


CONFIG_NAME = ".gauntlet.json"
CONFIG_ASK = ["integration_branch", "shared", "checks", "setup"]


def _nonempty_string(value):
    return isinstance(value, str) and value != ""


def _check_shared(value):
    if not isinstance(value, list):
        return None, "must be a list of relative paths"
    cleaned = []
    for i, entry in enumerate(value):
        if not _nonempty_string(entry):
            return None, "entry %d must be a non-empty string" % i
        if os.path.isabs(entry) or ".." in entry.split("/"):
            return None, "entry %d (%r) must be a relative path without '..'" % (i, entry)
        norm = os.path.normpath(entry)
        if norm == ".":
            return None, "entry %d (%r) must name a folder" % (i, entry)
        cleaned.append(norm)
    return cleaned, None


def _check_checks(value):
    if not isinstance(value, list):
        return "must be a list of {name, command} objects"
    for i, entry in enumerate(value):
        if not isinstance(entry, dict) or set(entry) != {"name", "command"}:
            return "entry %d must be an object with exactly 'name' and 'command'" % i
        if not (_nonempty_string(entry["name"]) and _nonempty_string(entry["command"])):
            return "entry %d needs non-empty string 'name' and 'command'" % i
    return None


HANDOFF_DEFAULTS = {"context_threshold": 0.65}


def _check_handoff(value):
    """The handoff settings with defaults filled in, and any problems keyed by dotted field."""
    if not isinstance(value, dict):
        return dict(HANDOFF_DEFAULTS), {"handoff": "must be an object"}
    fields = {}
    settings = dict(HANDOFF_DEFAULTS)
    for key in value:
        if key not in settings:
            fields["handoff." + key] = "unknown field"
    if "context_threshold" in value:
        threshold = value["context_threshold"]
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 < threshold < 1:
            fields["handoff.context_threshold"] = "must be a number between 0 and 1 (exclusive)"
        else:
            settings["context_threshold"] = threshold
    return settings, fields


def _check_review(value):
    """Validate optional .gauntlet.json review block; returns (settings, field_errors)."""
    if not isinstance(value, dict):
        return dict(REVIEW_DEFAULTS), {"review": "must be an object"}
    fields = {}
    settings = dict(REVIEW_DEFAULTS)
    for key in value:
        if key not in settings:
            fields["review." + key] = "unknown field"
    if "gate" in value:
        gate = value["gate"]
        if not isinstance(gate, str) or gate not in REVIEW_GATES:
            fields["review.gate"] = "must be one of %s" % ", ".join(REVIEW_GATES)
        else:
            settings["gate"] = gate
    if "factoryfloor_url" in value:
        url = value["factoryfloor_url"]
        if not isinstance(url, str) or not (url.startswith("http://") or url.startswith("https://")) or len(url) <= 8:
            fields["review.factoryfloor_url"] = "must be a non-empty http:// or https:// URL"
        else:
            settings["factoryfloor_url"] = url.rstrip("/")
    return settings, fields


def config_read(repo):
    """Read and validate <repo>/.gauntlet.json; return {path, config} with defaults filled in."""
    path = os.path.join(os.path.realpath(repo), CONFIG_NAME)
    if not os.path.isfile(path):
        raise GauntletError(
            "config_missing",
            "%s not found; provide integration_branch, shared, checks and setup to create it" % path,
            path=path,
            ask=list(CONFIG_ASK),
        )
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except ValueError as exc:
        raise GauntletError("config_invalid", "%s is not valid JSON" % path, path=path, fields={"$": str(exc)})
    if not isinstance(raw, dict):
        raise GauntletError(
            "config_invalid", "%s must hold a JSON object" % path, path=path, fields={"$": "must be a JSON object"}
        )

    fields = {}
    config = {"integration_branch": raw.get("integration_branch"), "shared": [], "checks": [], "setup": None}
    if not _nonempty_string(config["integration_branch"]):
        fields["integration_branch"] = "required; must be a non-empty string"
    if "shared" in raw:
        config["shared"], problem = _check_shared(raw["shared"])
        if problem:
            fields["shared"] = problem
    if "checks" in raw:
        problem = _check_checks(raw["checks"])
        if problem:
            fields["checks"] = problem
        config["checks"] = raw["checks"]
    if "setup" in raw:
        if raw["setup"] is not None and not isinstance(raw["setup"], str):
            fields["setup"] = "must be a string or null"
        config["setup"] = raw["setup"]
    config["handoff"], handoff_fields = _check_handoff(raw.get("handoff", {}))
    fields.update(handoff_fields)
    config["review"], review_fields = _check_review(raw.get("review", {}))
    fields.update(review_fields)
    for key in raw:
        if key not in config:
            fields[key] = "unknown field"
    if fields:
        raise GauntletError(
            "config_invalid", "%s has invalid fields: %s" % (path, ", ".join(sorted(fields))), path=path, fields=fields
        )
    return {"path": path, "config": config}


# ============================================================================
# worktrees
# ============================================================================


def worktree_new(loop, slice):
    """Create the slice's worktree and branch from the loop's integration branch."""
    validate_id(slice, "slice")
    state = load_loop(loop)
    repo = _loop_repo(state)
    integration = state["integration_branch"]
    shared = config_read(repo)["config"]["shared"]
    main = main_worktree(repo)
    path = _slice_path(main, loop, slice)
    branch = _slice_branch(loop, slice)

    if os.path.lexists(path):
        raise GauntletError("exists", "%s already exists" % path, path=path)
    if _branch_exists(repo, branch):
        raise GauntletError("exists", "branch %s already exists" % branch, branch=branch)
    missing = [entry for entry in shared if not os.path.exists(os.path.join(repo, entry))]
    if missing:
        raise GauntletError(
            "config_invalid",
            "shared folders missing in the integration worktree %s: %s" % (repo, ", ".join(missing)),
            path=os.path.join(repo, CONFIG_NAME),
            fields={"shared": "missing in %s: %s" % (repo, ", ".join(missing))},
        )
    base = run_git(repo, "rev-parse", "--verify", integration + "^{commit}")

    run_git(repo, "worktree", "add", "-q", "-b", branch, path, base)
    links = []
    try:
        for entry in shared:
            link = os.path.join(path, entry)
            if os.path.lexists(link):
                raise GauntletError(
                    "exists", "%s already exists in the new worktree (is %s tracked?)" % (link, entry), path=link
                )
            os.makedirs(os.path.dirname(link), exist_ok=True)
            os.symlink(os.path.join(repo, entry), link)
            links.append(link)
        _exclude(path, shared)
    except BaseException:
        for link in links:
            os.unlink(link)
        run_git(repo, "worktree", "remove", path)
        run_git(repo, "branch", "-D", branch)  # just created at `base`; it holds no work
        raise

    with _state_guard():
        state = load_loop(loop)
        entry = state.setdefault("slices", {}).setdefault(slice, {})
        entry.update(worktree=path, branch=branch)
        entry.pop("removed", None)
        save_loop(state)
    return {"loop": loop, "slice": slice, "worktree": path, "branch": branch, "base": base, "shared": shared}


def worktree_rm(loop, slice=None):
    """Remove merged slice worktrees (or one slice's); keep and report unmerged or dirty ones.

    With no slice, the loop's integration worktree is removed too when it is a linked worktree (never
    the main checkout), clean, fully merged into the integration branch, not the repo of another
    running loop (Q1), and none of the loop's slices was kept (Q1b). The integration branch is never
    deleted.
    """
    state = load_loop(loop)
    slices = state.get("slices") or {}
    if slice is not None:
        validate_id(slice, "slice")
        if slice not in slices:
            raise GauntletError(
                "unknown_loop", "loop %r has no slice %r" % (loop, slice), loop=loop, slice=slice, reason="no such slice"
            )
    repo = _loop_repo(state)
    integration = state["integration_branch"]
    main = main_worktree(repo)
    removed, kept = [], []

    for name in [slice] if slice is not None else sorted(slices):
        path = slices[name].get("worktree") or _slice_path(main, loop, name)
        branch = slices[name].get("branch") or _slice_branch(loop, name)
        report = {"slice": name, "worktree": path, "branch": branch}
        try:
            task_kept_ids, task_commits = _cleanup_slice_tasks_for_rm(repo, loop, name, branch, slices[name])
            reasons, commits = _blockers(repo, integration, path, branch)
            if task_kept_ids:
                reasons.insert(0, "tasks kept (%s)" % ", ".join(task_kept_ids))
                for sha in task_commits:
                    if sha not in commits:
                        commits.append(sha)
            if os.path.realpath(path) == main:
                reasons.insert(0, "main checkout")
            elif os.path.realpath(path) == repo:
                reasons.insert(0, "integration worktree")
            if branch == integration:
                reasons.append("integration branch")
            if not reasons:
                if os.path.isdir(path):
                    run_git(repo, "worktree", "remove", path)
                if _branch_exists(repo, branch):
                    # -D, not -d: rev-list proved the branch is merged into the integration branch,
                    # which need not be the branch checked out where git runs.
                    run_git(repo, "branch", "-D", branch)
        except GauntletError as exc:
            reasons, commits = ["git failed: %s" % exc.message], []
        if reasons:
            kept.append(dict(report, reason=", ".join(reasons), commits=commits))
        else:
            removed.append(report)

    if slice is None:
        report = {"slice": None, "worktree": repo, "branch": integration}
        reasons, commits = _blockers(main, integration, repo, None)
        if kept:
            reasons.insert(0, "slices kept")  # Q1b: kept slices may link to its shared folders
        if repo == main:
            reasons.insert(0, "main checkout")
        others = [
            other["loop"]
            for other in running_loops()
            if other["loop"] != loop and _same_path(_wt_integration_worktree(other), repo)
        ]
        if others:
            reasons.append("repo of running loop %s" % ", ".join(others))
        if not reasons:
            try:
                run_git(main, "worktree", "remove", repo)
            except GauntletError as exc:
                reasons = ["git failed: %s" % exc.message]
        if reasons:
            kept.append(dict(report, reason=", ".join(reasons), commits=commits))
        else:
            removed.append(report)

    names = [report["slice"] for report in removed if report["slice"] is not None]
    if names:
        stamp = now_iso()
        with _state_guard():
            state = load_loop(loop)
            for name in names:
                state.setdefault("slices", {}).setdefault(name, {})["removed"] = stamp
            save_loop(state)
    return {"removed": removed, "kept": kept}


def _slice_path(main, loop, slice):
    """<parent of main worktree>/<main worktree basename>-<loop>-<slice>."""
    return os.path.join(os.path.dirname(main), "%s-%s-%s" % (os.path.basename(main), loop, slice))


def _slice_branch(loop, slice):
    return "gauntlet/%s/%s" % (loop, slice)


def _wt_integration_worktree(state):
    """The loop's integration worktree as recorded: `integration_worktree`, else `repo` (Q1a).

    Legacy files may keep them apart (`repo` the main checkout, `integration_worktree` a linked worktree).
    """
    return state.get("integration_worktree") or state.get("repo")


def _loop_repo(state):
    """The loop's integration worktree as a real path; unknown_loop if the state records none."""
    repo = _wt_integration_worktree(state)
    if not repo:
        raise GauntletError("unknown_loop", "loop %r records no repo" % state["loop"], loop=state["loop"], reason="no repo")
    return os.path.realpath(repo)


def _same_path(path, other):
    return bool(path) and os.path.realpath(path) == other


def _branch_exists(repo, branch):
    try:
        run_git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/" + branch)
    except GauntletError:
        return False
    return True


def _blockers(repo, integration, path, branch):
    """(reasons, commits) that stop removing worktree `path` and `branch` (None: no branch to delete).

    commits are those missing from the integration branch, on `branch` or on the worktree's HEAD
    (which catches a detached HEAD). A worktree with uncommitted or untracked changes is dirty;
    ignored files, such as the shared links, don't count.
    """
    reasons, commits = [], []
    tips = []
    if os.path.isdir(path):
        if run_git(path, "status", "--porcelain"):
            reasons.append("dirty")
        tips.append((path, "HEAD"))
    if branch is not None and _branch_exists(repo, branch):
        tips.append((repo, branch))
    for cwd, tip in tips:
        for sha in run_git(cwd, "rev-list", "%s..%s" % (integration, tip)).split():
            if sha not in commits:
                commits.append(sha)
    if commits:
        reasons.insert(0, "unmerged (%d commits)" % len(commits))
    return reasons, commits


def _exclude(worktree, shared):
    """Add an anchored `/<entry>` line per shared folder to the repo's common info/exclude, if missing.

    Only the common file works: git ignores info/exclude in a linked worktree's own git dir (Q2).
    """
    path = run_git(worktree, "rev-parse", "--git-path", "info/exclude")
    path = os.path.join(worktree, path)
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        text = ""
    present = {line.strip() for line in text.split("\n")}
    wanted = ["/" + entry for entry in shared if "/" + entry not in present]
    if not wanted:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        if text and not text.endswith("\n"):
            f.write("\n")
        f.write("".join(line + "\n" for line in wanted))


# ============================================================================
# locks
# ============================================================================


LOCK_STALE = datetime.timedelta(minutes=30)


def _lock_target(loop):
    """(lock path, main worktree, integration branch) for the loop, from its state."""
    state = load_loop(loop)
    repo = state.get("repo") or state.get("integration_worktree")
    branch = state.get("integration_branch")
    if not (isinstance(repo, str) and repo and isinstance(branch, str) and branch):
        raise GauntletError(
            "unknown_loop",
            "loop %r has no repo and integration branch in its state" % loop,
            loop=loop,
            reason="state has no repo or integration_branch",
        )
    main = main_worktree(repo)
    name = "%s--%s.lock" % (os.path.basename(main), branch.replace("/", "%2F"))
    return os.path.join(state_dir(), name), main, branch


def _read_lock(path):
    """The lock file's content plus `stale`, or None if there is no lock file.

    An unreadable lock (for example one caught mid-write) has holder None and is dated by its mtime.
    """
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        mtime = os.stat(path).st_mtime
    except FileNotFoundError:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        data = {"loop": None}
    taken = _parse_time(data.get("acquired"))
    if taken is None:
        taken = datetime.datetime.fromtimestamp(mtime).astimezone()
        data["acquired"] = taken.isoformat(timespec="seconds")
    data["stale"] = datetime.datetime.now().astimezone() - taken >= LOCK_STALE
    return data


def _parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return moment if moment.utcoffset() is not None else moment.astimezone()


_locks_guard = _dir_guard


def _write_lock(path, content, replace):
    """Create the lock file with O_CREAT|O_EXCL, or atomically replace one this call may take over."""
    text = json.dumps(content, indent=2) + "\n"
    if not replace:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        return
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".lock.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def lock_acquire(loop):
    """Take the merge lock for the loop's repo and integration branch.

    Refused while another loop holds a lock younger than 30 minutes; a stale lock is taken over, and
    the holder re-acquiring refreshes the time.
    """
    path, main, branch = _lock_target(loop)
    with _locks_guard():
        current = _read_lock(path)
        if current is not None and current.get("loop") != loop and not current["stale"]:
            raise GauntletError(
                "lock_held",
                "the merge lock for %s %s is held by loop %r since %s"
                % (os.path.basename(main), branch, current.get("loop"), current["acquired"]),
                holder=current.get("loop"),
                acquired=current["acquired"],
                lock=path,
            )
        content = {"loop": loop, "repo": main, "branch": branch, "acquired": now_iso()}
        _write_lock(path, content, replace=current is not None)
    return dict(content, lock=path)


def lock_release(loop):
    """Release the merge lock the loop holds; only the holder can release it."""
    path, main, branch = _lock_target(loop)
    with _locks_guard():
        current = _read_lock(path)
        if current is None or current.get("loop") != loop:
            holder = current.get("loop") if current else None
            raise GauntletError(
                "not_holder",
                "loop %r does not hold the merge lock for %s %s (holder: %s)"
                % (loop, os.path.basename(main), branch, holder or "none"),
                holder=holder,
                lock=path,
            )
        os.unlink(path)
    return {"released": True, "lock": path}


# tasks (slice-scoped t1..tN) + slice merge locks + human review gate


def _task_path(loop, slice, task):
    """<state_dir>/worktrees/<loop>/<slice>/<task>."""
    return os.path.join(state_dir(), "worktrees", loop, slice, task)


def _task_branch(loop, slice, task, round=1):
    """Namespaced under gauntlet-task/ to avoid git ref D/F collision with gauntlet/<loop>/<slice>."""
    if round <= 1:
        return "gauntlet-task/%s/%s/%s" % (loop, slice, task)
    return "gauntlet-task/%s/%s/%s-r%d" % (loop, slice, task, round)


def _slice_lock_path(loop, slice):
    """Isolated slice merge lock under <state_dir>/slice-locks/<loop>--<slice>.lock."""
    return os.path.join(state_dir(), "slice-locks", "%s--%s.lock" % (loop, slice))


def _slice_lock_acquire(loop, slice, task):
    path = _slice_lock_path(loop, slice)
    with _locks_guard():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        current = _read_lock(path)
        if current is not None and current.get("task") != task and not current["stale"]:
            raise GauntletError(
                "lock_held",
                "the slice merge lock for %s/%s is held by task %r since %s"
                % (loop, slice, current.get("task"), current["acquired"]),
                holder=current.get("task"),
                acquired=current["acquired"],
                lock=path,
            )
        content = {"loop": loop, "slice": slice, "task": task, "acquired": now_iso()}
        _write_lock(path, content, replace=current is not None)
    return dict(content, lock=path)


def _slice_lock_release(loop, slice, task):
    path = _slice_lock_path(loop, slice)
    with _locks_guard():
        current = _read_lock(path)
        if current is not None and current.get("task") == task:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass


def _validate_task_list(tasks):
    """Validate task_plan items (id, title, depends_on, uniqueness, cycles); return cleaned list."""
    if not isinstance(tasks, list) or len(tasks) == 0:
        raise GauntletError("invalid_task", "tasks must be a non-empty array")
    cleaned = []
    seen = set()
    for i, item in enumerate(tasks):
        if not isinstance(item, dict):
            raise GauntletError("invalid_task", "task entry %d must be an object" % i)
        tid = validate_task_id(item.get("id"))
        if tid in seen:
            raise GauntletError("invalid_task", "duplicate task id %r" % tid, task=tid)
        seen.add(tid)
        title = item.get("title")
        if not isinstance(title, str) or not title.strip():
            raise GauntletError("invalid_task", "task %r requires a non-empty string title" % tid, task=tid)
        raw_purpose = item.get("purpose")
        if raw_purpose is not None:
            if not isinstance(raw_purpose, str) or not raw_purpose.strip():
                raise GauntletError("invalid_task", "task %r purpose must be a non-empty string when provided" % tid, task=tid)
            purpose = raw_purpose.strip()
        else:
            purpose = None
        deps = item.get("depends_on", [])
        if deps is None:
            deps = []
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise GauntletError("invalid_task", "task %r depends_on must be an array of task ids" % tid, task=tid)
        cleaned.append({"id": tid, "title": title.strip(), "purpose": purpose, "depends_on": list(deps)})

    dep_map = {}
    for entry in cleaned:
        tid = entry["id"]
        for dep in entry["depends_on"]:
            if dep == tid:
                raise GauntletError("invalid_task", "task %r cannot depend on itself" % tid, task=tid)
            if dep not in seen:
                raise GauntletError("invalid_task", "task %r depends on unknown task %r" % (tid, dep), task=tid)
        dep_map[tid] = entry["depends_on"]

    # Detect dependency cycles via 3-color DFS (0=unvisited, 1=visiting, 2=done).
    color = {tid: 0 for tid in dep_map}

    def dfs(node):
        color[node] = 1
        for dep in dep_map[node]:
            if color[dep] == 1:
                raise GauntletError("invalid_task", "dependency cycle involving task %r" % node, task=node)
            if color[dep] == 0:
                dfs(dep)
        color[node] = 2

    for tid in dep_map:
        if color[tid] == 0:
            dfs(tid)
    return cleaned


def task_plan(loop, slice, tasks):
    """Record or idempotently update ordered slice-scoped tasks (t1..tN) in loop state."""
    validate_id(loop)
    validate_id(slice, "slice")
    cleaned = _validate_task_list(tasks)
    stamp = now_iso()
    with _state_guard():
        state = load_loop(loop)
        slice_entry = state.setdefault("slices", {}).setdefault(slice, {})
        existing = slice_entry.get("tasks") if isinstance(slice_entry.get("tasks"), dict) else {}
        merged = {}
        for item in cleaned:
            tid = item["id"]
            if tid in existing and isinstance(existing[tid], dict):
                entry = dict(existing[tid])
                entry["id"] = tid
                entry["title"] = item["title"]
                if item["purpose"] is not None:
                    entry["purpose"] = item["purpose"]
                elif not entry.get("purpose"):
                    entry["purpose"] = item["title"]
                entry["depends_on"] = item["depends_on"]
                entry.setdefault("status", "queued")
                entry.setdefault("round", 1)
                entry.setdefault("history", [])
                entry["updated"] = stamp
            else:
                entry = {
                    "id": tid,
                    "title": item["title"],
                    "purpose": item["purpose"] or item["title"],
                    "depends_on": item["depends_on"],
                    "status": "queued",
                    "round": 1,
                    "branch": None,
                    "worktree": None,
                    "base_commit": None,
                    "head_commit": None,
                    "merge_commit": None,
                    "history": [],
                    "summary": None,
                    "verdict": None,
                    "started": None,
                    "updated": stamp,
                }
            merged[tid] = entry
        # Preserve any previously started task even if omitted from a re-plan.
        for tid, old in existing.items():
            if tid not in merged and isinstance(old, dict) and old.get("status") not in (None, "queued"):
                merged[tid] = old
        slice_entry["tasks"] = merged
        save_loop(state)
    return {"loop": loop, "slice": slice, "tasks": merged}


def task_start(loop, slice, task, title=None):
    """Create an ephemeral task branch and worktree off the slice branch HEAD and mark it building."""
    validate_id(loop)
    validate_id(slice, "slice")
    validate_task_id(task)

    with _state_guard():
        state = load_loop(loop)
        slices = state.get("slices") or {}
        if slice not in slices or not isinstance(slices[slice], dict):
            raise GauntletError("unknown_loop", "loop %r has no slice %r" % (loop, slice), loop=loop, slice=slice)
        repo = _loop_repo(state)
        main = main_worktree(repo)
        slice_entry = slices[slice]
        slice_wt = slice_entry.get("worktree") or _slice_path(main, loop, slice)
        slice_branch = slice_entry.get("branch") or _slice_branch(loop, slice)
        if not os.path.isdir(slice_wt) or not _branch_exists(repo, slice_branch):
            raise GauntletError(
                "unknown_loop",
                "slice %r in loop %r has no active worktree or branch" % (slice, loop),
                loop=loop,
                slice=slice,
            )

        existing = (slice_entry.get("tasks") or {}).get(task)
        if isinstance(existing, dict) and existing.get("status") == "building":
            raise GauntletError("exists", "task %s/%s is already building" % (slice, task), task=task)

        history = list(existing.get("history") or []) if isinstance(existing, dict) else []
        if isinstance(existing, dict) and existing.get("merge_commit"):
            prev_round = int(existing.get("round") or 1)
            history.append(
                {
                    "round": prev_round,
                    "base_commit": existing.get("base_commit"),
                    "head_commit": existing.get("head_commit"),
                    "merge_commit": existing.get("merge_commit"),
                    "merged_at": existing.get("merged_at"),
                }
            )
            round_num = prev_round + 1
        else:
            round_num = int(existing.get("round") or 1) if isinstance(existing, dict) else 1

        path = _task_path(loop, slice, task)
        branch = _task_branch(loop, slice, task, round_num)
        if os.path.lexists(path):
            raise GauntletError("exists", "%s already exists" % path, path=path)
        if _branch_exists(repo, branch):
            raise GauntletError("exists", "branch %s already exists" % branch, branch=branch)

        shared = config_read(repo)["config"]["shared"]
        missing = [entry for entry in shared if not os.path.exists(os.path.join(repo, entry))]
        if missing:
            raise GauntletError(
                "config_invalid",
                "shared folders missing in the integration worktree %s: %s" % (repo, ", ".join(missing)),
                path=os.path.join(repo, CONFIG_NAME),
                fields={"shared": "missing in %s: %s" % (repo, ", ".join(missing))},
            )

        base = run_git(slice_wt, "rev-parse", "--verify", slice_branch + "^{commit}")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        run_git(repo, "worktree", "add", "-q", "-b", branch, path, base)
        links = []
        try:
            for entry in shared:
                link = os.path.join(path, entry)
                if os.path.lexists(link):
                    raise GauntletError(
                        "exists", "%s already exists in the new worktree (is %s tracked?)" % (link, entry), path=link
                    )
                os.makedirs(os.path.dirname(link), exist_ok=True)
                os.symlink(os.path.join(repo, entry), link)
                links.append(link)
            _exclude(path, shared)
        except BaseException:
            for link in links:
                if os.path.lexists(link):
                    os.unlink(link)
            run_git(repo, "worktree", "remove", path)
            run_git(repo, "branch", "-D", branch)
            raise

        real_path = os.path.realpath(path)
        stamp = now_iso()
        tasks_map = slice_entry.setdefault("tasks", {})
        entry = dict(existing) if isinstance(existing, dict) else {"id": task, "depends_on": []}
        entry["id"] = task
        if title is not None:
            entry["title"] = title
        else:
            entry.setdefault("title", task)
        entry.setdefault("depends_on", [])
        entry.update(
            status="building",
            round=round_num,
            branch=branch,
            worktree=real_path,
            base_commit=base,
            head_commit=None,
            merge_commit=None,
            history=history,
            started=stamp,
            updated=stamp,
        )
        entry.pop("removed", None)
        entry.pop("merged_at", None)
        tasks_map[task] = entry
        save_loop(state)
    return {
        "loop": loop,
        "slice": slice,
        "task": task,
        "round": round_num,
        "branch": branch,
        "worktree": real_path,
        "base_commit": base,
        "shared": shared,
    }


def task_update(loop, slice, task, status=None, summary=None, head_commit=None, verdict=None):
    """Update live status/summary/head_commit/verdict on a slice task."""
    validate_id(loop)
    validate_id(slice, "slice")
    validate_task_id(task)
    if status is not None and status not in TASK_STATUSES:
        raise GauntletError(
            "invalid_status",
            "task status %r must be one of %s" % (status, ", ".join(TASK_STATUSES)),
            status=status,
            allowed=list(TASK_STATUSES),
        )
    with _state_guard():
        state = load_loop(loop)
        slices = state.get("slices") or {}
        if slice not in slices or not isinstance(slices[slice], dict):
            raise GauntletError("unknown_loop", "loop %r has no slice %r" % (loop, slice), loop=loop, slice=slice)
        tasks_map = slices[slice].get("tasks") or {}
        if task not in tasks_map or not isinstance(tasks_map[task], dict):
            raise GauntletError(
                "unknown_loop", "slice %r in loop %r has no task %r" % (slice, loop, task), loop=loop, slice=slice, task=task
            )
        entry = tasks_map[task]
        if status is not None:
            entry["status"] = status
        if summary is not None:
            entry["summary"] = summary
        if head_commit is not None:
            entry["head_commit"] = head_commit
        if verdict is not None:
            entry["verdict"] = verdict
        entry["updated"] = now_iso()
        save_loop(state)
        result = dict(entry)
    return {"loop": loop, "slice": slice, "task": task, "state": result}


def task_merge(loop, slice, task, message=None):
    """Merge a task branch --no-ff into its slice branch under a slice merge lock, then remove task worktree/branch."""
    validate_id(loop)
    validate_id(slice, "slice")
    validate_task_id(task)

    _slice_lock_acquire(loop, slice, task)
    try:
        state = load_loop(loop)
        slices = state.get("slices") or {}
        if slice not in slices or not isinstance(slices[slice], dict):
            raise GauntletError("unknown_loop", "loop %r has no slice %r" % (loop, slice), loop=loop, slice=slice)
        repo = _loop_repo(state)
        main = main_worktree(repo)
        slice_entry = slices[slice]
        slice_wt = slice_entry.get("worktree") or _slice_path(main, loop, slice)
        slice_branch = slice_entry.get("branch") or _slice_branch(loop, slice)
        tasks_map = slice_entry.get("tasks") or {}
        if task not in tasks_map or not isinstance(tasks_map[task], dict):
            raise GauntletError(
                "unknown_loop", "slice %r in loop %r has no task %r" % (slice, loop, task), loop=loop, slice=slice, task=task
            )
        entry = tasks_map[task]
        round_num = int(entry.get("round") or 1)
        task_wt = entry.get("worktree") or _task_path(loop, slice, task)
        task_branch = entry.get("branch") or _task_branch(loop, slice, task, round_num)
        base_commit = entry.get("base_commit")
        if not os.path.isdir(slice_wt) or not _branch_exists(repo, slice_branch):
            raise GauntletError("unknown_loop", "slice %r has no active worktree or branch" % slice, loop=loop, slice=slice)
        if not os.path.isdir(task_wt) or not _branch_exists(repo, task_branch):
            raise GauntletError(
                "unknown_loop", "task %s/%s has no active worktree or branch" % (slice, task), loop=loop, slice=slice, task=task
            )

        if run_git(task_wt, "status", "--porcelain"):
            raise GauntletError("dirty", "task worktree %s has uncommitted changes" % task_wt, worktree=task_wt)
        if run_git(slice_wt, "status", "--porcelain"):
            raise GauntletError("dirty", "slice worktree %s has uncommitted changes" % slice_wt, worktree=slice_wt)

        base_ref = base_commit or slice_branch
        commits_ahead = run_git(task_wt, "rev-list", "%s..%s" % (base_ref, task_branch)).split()
        if not commits_ahead:
            raise GauntletError(
                "no_commits", "task %s/%s has no commits ahead of %s" % (slice, task, base_ref), task=task, base=base_ref
            )

        head_commit = run_git(task_wt, "rev-parse", "HEAD")
        title = entry.get("title") or task
        if message:
            commit_msg = message
        elif round_num > 1:
            commit_msg = "task(%s/%s r%d): %s" % (slice, task, round_num, title)
        else:
            commit_msg = "task(%s/%s): %s" % (slice, task, title)

        try:
            run_git(slice_wt, "merge", "--no-ff", "-m", commit_msg, task_branch)
        except GauntletError as exc:
            try:
                run_git(slice_wt, "merge", "--abort")
            except GauntletError:
                pass
            raise GauntletError(
                "merge_conflict",
                "merging %s into %s conflicted; merge aborted and task worktree preserved" % (task_branch, slice_branch),
                task=task,
                branch=task_branch,
                worktree=task_wt,
                stderr=exc.details.get("stderr", ""),
            )

        merge_commit = run_git(slice_wt, "rev-parse", "HEAD")
        run_git(repo, "worktree", "remove", task_wt)
        run_git(repo, "branch", "-D", task_branch)

        stamp = now_iso()
        with _state_guard():
            fresh = load_loop(loop)
            s_entry = fresh.setdefault("slices", {}).setdefault(slice, {})
            t_entry = s_entry.setdefault("tasks", {}).setdefault(task, dict(entry))
            t_entry.update(
                base_commit=base_commit or base_ref,
                head_commit=head_commit,
                merge_commit=merge_commit,
                status="review",
                merged_at=stamp,
                updated=stamp,
                removed=stamp,
            )
            s_entry["commit"] = merge_commit
            save_loop(fresh)

        return {
            "loop": loop,
            "slice": slice,
            "task": task,
            "round": round_num,
            "base_commit": base_commit or base_ref,
            "head_commit": head_commit,
            "merge_commit": merge_commit,
            "removed": {"worktree": task_wt, "branch": task_branch},
        }
    finally:
        _slice_lock_release(loop, slice, task)


def _cleanup_slice_tasks_for_rm(repo, loop, slice, slice_branch, slice_entry):
    """Remove any clean merged task worktrees/branches under slice; return (kept_task_ids, unmerged_commits)."""
    tasks_map = slice_entry.get("tasks")
    if not isinstance(tasks_map, dict) or not tasks_map:
        return [], []
    kept_ids, unmerged_commits = [], []
    for tid, info in sorted(tasks_map.items()):
        if not isinstance(info, dict):
            continue
        round_num = int(info.get("round") or 1)
        t_path = info.get("worktree") or _task_path(loop, slice, tid)
        t_branch = info.get("branch") or _task_branch(loop, slice, tid, round_num)
        wt_exists = os.path.isdir(t_path)
        br_exists = _branch_exists(repo, t_branch)
        if not wt_exists and not br_exists:
            continue
        if _branch_exists(repo, slice_branch):
            reasons, commits = _blockers(repo, slice_branch, t_path, t_branch)
        else:
            reasons, commits = ["slice branch missing"], []
        if not reasons:
            if wt_exists:
                run_git(repo, "worktree", "remove", t_path)
            if br_exists:
                run_git(repo, "branch", "-D", t_branch)
        else:
            kept_ids.append(tid)
            for sha in commits:
                if sha not in unmerged_commits:
                    unmerged_commits.append(sha)
    return kept_ids, unmerged_commits


def task_rm(loop, slice, task=None):
    """Remove clean, slice-merged task worktrees/branches; keep and report dirty or unmerged ones."""
    validate_id(loop)
    validate_id(slice, "slice")
    if task is not None:
        validate_task_id(task)

    state = load_loop(loop)
    slices = state.get("slices") or {}
    if slice not in slices or not isinstance(slices[slice], dict):
        raise GauntletError("unknown_loop", "loop %r has no slice %r" % (loop, slice), loop=loop, slice=slice)
    tasks_map = slices[slice].get("tasks") or {}
    if task is not None and task not in tasks_map:
        raise GauntletError(
            "unknown_loop", "slice %r in loop %r has no task %r" % (slice, loop, task), loop=loop, slice=slice, task=task
        )
    repo = _loop_repo(state)
    slice_branch = slices[slice].get("branch") or _slice_branch(loop, slice)
    targets = [task] if task is not None else sorted(tasks_map)
    removed, kept = [], []

    for tid in targets:
        info = tasks_map[tid]
        round_num = int(info.get("round") or 1)
        t_path = info.get("worktree") or _task_path(loop, slice, tid)
        t_branch = info.get("branch") or _task_branch(loop, slice, tid, round_num)
        report = {"task": tid, "worktree": t_path, "branch": t_branch}
        try:
            reasons, commits = _blockers(repo, slice_branch, t_path, t_branch)
            if not reasons:
                if os.path.isdir(t_path):
                    run_git(repo, "worktree", "remove", t_path)
                if _branch_exists(repo, t_branch):
                    run_git(repo, "branch", "-D", t_branch)
        except GauntletError as exc:
            reasons, commits = ["git failed: %s" % exc.message], []
        if reasons:
            kept.append(dict(report, reason=", ".join(reasons), commits=commits))
        else:
            removed.append(report)

    if removed:
        stamp = now_iso()
        with _state_guard():
            fresh = load_loop(loop)
            t_map = fresh.setdefault("slices", {}).setdefault(slice, {}).setdefault("tasks", {})
            for item in removed:
                if item["task"] in t_map:
                    t_map[item["task"]]["removed"] = stamp
            save_loop(fresh)
    return {"removed": removed, "kept": kept}


def review_check(loop, slice):
    """Check optional human review gate against Factory Floor; fails closed when gate == 'human'."""
    validate_id(loop)
    validate_id(slice, "slice")
    state = load_loop(loop)
    slices = state.get("slices") or {}
    if slice not in slices or not isinstance(slices[slice], dict):
        raise GauntletError("unknown_loop", "loop %r has no slice %r" % (loop, slice), loop=loop, slice=slice)
    repo = _loop_repo(state)
    review_cfg = config_read(repo)["config"]["review"]
    gate = review_cfg["gate"]
    if gate == "none":
        return {"loop": loop, "slice": slice, "gate": "none", "allowed": True, "status": "skipped", "blocking": [], "tasks": {}}

    base_url = review_cfg["factoryfloor_url"].rstrip("/")
    query = urllib.parse.urlencode({"loop": loop, "slice": slice})
    url = "%s/api/v1/reviews?%s" % (base_url, query)
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            if getattr(resp, "status", 200) != 200:
                raise GauntletError(
                    "review_unavailable",
                    "Factory Floor returned HTTP %s for %s/%s" % (resp.status, loop, slice),
                    url=url,
                )
            raw_body = resp.read().decode("utf-8")
    except GauntletError:
        raise
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        raise GauntletError(
            "review_unavailable",
            "Factory Floor returned HTTP %s for %s/%s" % (code, loop, slice),
            url=url,
        )
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError) as exc:
        raise GauntletError(
            "review_unavailable",
            "could not reach Factory Floor review API at %s: %s" % (url, exc),
            url=url,
        )

    try:
        payload = json.loads(raw_body)
    except ValueError as exc:
        raise GauntletError("review_unavailable", "invalid JSON from Factory Floor at %s: %s" % (url, exc), url=url)

    if (
        not isinstance(payload, dict)
        or payload.get("status") not in REVIEW_STATUSES
        or not isinstance(payload.get("tasks"), dict)
    ):
        raise GauntletError(
            "review_unavailable",
            "malformed review response from Factory Floor at %s (expected status and tasks object)" % url,
            url=url,
        )
    resp_tasks = payload["tasks"]
    for tid, entry in resp_tasks.items():
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("decision"), str)
            or not isinstance(entry.get("stale"), bool)
        ):
            raise GauntletError(
                "review_unavailable",
                "malformed task entry %r in Factory Floor response at %s" % (tid, url),
                url=url,
            )

    slice_tasks = slices[slice].get("tasks")
    required_ids = list(slice_tasks) if isinstance(slice_tasks, dict) and slice_tasks else ["slice"]
    blocking = []
    for tid in required_ids:
        entry = resp_tasks.get(tid)
        if entry is None:
            blocking.append({"task": tid, "decision": "pending", "stale": False, "note": "not reported by Factory Floor"})
        elif entry["decision"] != "approved" or entry["stale"]:
            blocking.append(
                {
                    "task": tid,
                    "decision": entry["decision"],
                    "stale": entry["stale"],
                    "note": entry.get("note") or "",
                }
            )

    allowed = payload["status"] == "approved" and len(blocking) == 0
    if allowed:
        out_status = "approved"
    elif payload["status"] == "changes_requested" or any(
        b["decision"] == "changes_requested" and not b["stale"] for b in blocking
    ):
        out_status = "changes_requested"
    else:
        out_status = "pending"
    return {
        "loop": loop,
        "slice": slice,
        "gate": "human",
        "allowed": allowed,
        "status": out_status,
        "blocking": blocking,
        "tasks": resp_tasks,
    }


def gate_record(repo, change, verdict, prd=None, gap=None):
    """Durably record an eta pre-flight gate verdict under <state_dir>/gates/<project>--<change>.json."""
    if not isinstance(change, str) or ".." in change or "/" in change or not CHANGE_ID_PATTERN.fullmatch(change):
        raise GauntletError(
            "invalid_id",
            "change name %r must match ^[a-z0-9][a-z0-9._-]{0,63}$ without '/' or '..'" % (change,),
            kind="change",
        )
    if verdict not in GATE_VERDICTS:
        raise GauntletError(
            "invalid_status",
            "gate verdict %r must be one of %s" % (verdict, ", ".join(GATE_VERDICTS)),
            verdict=verdict,
            allowed=list(GATE_VERDICTS),
        )
    if verdict == "HOLD":
        if not isinstance(gap, str) or not gap.strip():
            raise GauntletError("invalid_gate", "a non-empty gap is required when recording a HOLD gate verdict")
        gap_val = gap
    else:
        gap_val = None if not gap else gap

    repo_root = os.path.realpath(main_worktree(repo))
    project = os.path.basename(repo_root)
    gates_dir = os.path.join(state_dir(), "gates")
    path = os.path.join(gates_dir, "%s--%s.json" % (project, change))
    record = {
        "schema": SCHEMA,
        "project": project,
        "repo": repo_root,
        "change": change,
        "prd": prd,
        "verdict": verdict,
        "gap": gap_val,
        "recorded_at": now_iso(),
    }
    text = json.dumps(record, indent=2) + "\n"
    with _state_guard():
        os.makedirs(gates_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=gates_dir, prefix=".gate.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise
    return dict(record, path=path)


# ============================================================================
# status
# ============================================================================


def _read_git(path, *args):
    """git output without taking optional locks (status never writes, not even an index refresh); None on failure."""
    try:
        return run_git(path, "--no-optional-locks", *args)
    except GauntletError:
        return None


def _held_locks():
    """{loop id: lock} for every readable lock file in the state folder."""
    folder = state_dir()
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return {}
    held = {}
    for name in names:
        path = os.path.join(folder, name)
        if not name.endswith(".lock") or not os.path.isfile(path):
            continue
        try:
            lock = _read_lock(path)
        except OSError:
            continue
        if lock is not None and isinstance(lock.get("loop"), str):
            entry = {"lock": path}
            entry.update(lock)
            held.setdefault(lock["loop"], entry)
    return held


def _integration_worktree(state):
    """The loop's integration worktree: `integration_worktree`, else `repo` (legacy files keep the main
    checkout in `repo`), as a real path; None if the state has neither."""
    path = state.get("integration_worktree") or state.get("repo")
    return os.path.realpath(path) if isinstance(path, str) else None


def _loop_worktrees(state):
    """(integration entry or None, slice entries) for the loop's worktrees that exist on disk.

    The integration worktree is listed only when it is a linked worktree, never the main checkout.
    """
    integration = None
    path = _integration_worktree(state)
    if path and os.path.isdir(path):
        try:
            linked = main_worktree(path) != path
        except GauntletError:
            linked = False
        if linked:
            integration = {"name": "integration", "path": path, "branch": _worktree_branches(path).get(path)}
    found = []
    slices = state.get("slices")
    for name, info in (slices.items() if isinstance(slices, dict) else ()):
        if not isinstance(info, dict):
            continue
        worktree = info.get("worktree")
        if isinstance(worktree, str) and os.path.isdir(worktree):
            path = os.path.realpath(worktree)
            branch = _worktree_branches(path).get(path) or info.get("branch")
            found.append({"name": name, "path": path, "branch": branch})
        tasks_map = info.get("tasks")
        for tid, tinfo in (tasks_map.items() if isinstance(tasks_map, dict) else ()):
            t_wt = tinfo.get("worktree") if isinstance(tinfo, dict) else None
            if not isinstance(t_wt, str) or not os.path.isdir(t_wt):
                continue
            t_path = os.path.realpath(t_wt)
            t_branch = _worktree_branches(t_path).get(t_path) or tinfo.get("branch")
            found.append({"name": "%s/%s" % (name, tid), "path": t_path, "branch": t_branch})
    return integration, found


def _worktree_branches(path):
    """{worktree path: branch} for the repo containing `path` (detached worktrees are left out)."""
    listing = _read_git(path, "worktree", "list", "--porcelain") or ""
    branches, current = {}, None
    for line in listing.splitlines():
        if line.startswith("worktree "):
            current = os.path.realpath(line[len("worktree ") :])
        elif line.startswith("branch refs/heads/") and current:
            branches[current] = line[len("branch refs/heads/") :]
    return branches


def _task_summary(state):
    """Task summary for status(), or None if no slice in the loop has decomposed tasks."""
    slices = state.get("slices")
    if not isinstance(slices, dict):
        return None
    total = 0
    by_status = {}
    slice_summaries = {}
    for sname, sinfo in slices.items():
        if not isinstance(sinfo, dict):
            continue
        tasks_map = sinfo.get("tasks")
        if not isinstance(tasks_map, dict) or not tasks_map:
            continue
        items = []
        for tid, tinfo in tasks_map.items():
            if not isinstance(tinfo, dict):
                continue
            st = tinfo.get("status") or "queued"
            total += 1
            by_status[st] = by_status.get(st, 0) + 1
            items.append(
                {
                    "id": tinfo.get("id") or tid,
                    "title": tinfo.get("title") or tid,
                    "purpose": tinfo.get("purpose") or tinfo.get("title") or tid,
                    "status": st,
                    "round": int(tinfo.get("round") or 1),
                    "merge_commit": tinfo.get("merge_commit"),
                }
            )
        if items:
            slice_summaries[sname] = items
    if total == 0:
        return None
    return {"total": total, "by_status": by_status, "slices": slice_summaries}


def status():
    """Every loop with its worktrees and lock; finished loops with leftovers are flagged. Never writes."""
    loops = list_loops()
    locks = _held_locks()
    entries = []
    for state in loops:
        in_use = {_integration_worktree(o) for o in loops if o is not state and o.get("status") == "running"}
        finished = state.get("status") in END_STATUSES
        integration, slices = _loop_worktrees(state)
        worktrees = ([integration] if integration else []) + slices
        # Q1a: a finished loop's integration worktree is a leftover unless another running loop uses it.
        leftover = finished and bool(slices or (integration and integration["path"] not in in_use))
        entry = {
            "loop": state["loop"],
            "repo": state.get("repo") or state.get("integration_worktree"),
            "change": state.get("change"),
            "phase": state.get("phase"),
            "status": state.get("status"),
            "finished": finished,
            "leftover": leftover,
            "worktrees": worktrees,
            "lock": locks.get(state["loop"]),
        }
        task_sum = _task_summary(state)
        if task_sum is not None:
            entry["tasks"] = task_sum
        entries.append(entry)
    return {"loops": entries}


# ============================================================================
# registry + MCP + CLI
# ============================================================================


def _string(description):
    return {"type": "string", "description": description}


def _schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


LOOP_ARG = _string("Loop id: kebab-case, at most 24 characters.")
SLICE_ARG = _string("Slice name: kebab-case, at most 24 characters.")
TASK_ARG = _string("Slice-scoped task id matching t1..tN (^t[1-9][0-9]*$).")

TOOLS = {
    "loop_start": (
        loop_start,
        "Register a running loop: id, repo (integration worktree), OpenSpec change, integration branch "
        "(defaults to .gauntlet.json's). Refuses a duplicate id or the same change in the same repo; "
        "reports config_missing when the repo has no .gauntlet.json.",
        _schema(
            {
                "loop": LOOP_ARG,
                "repo": _string("Path of the integration worktree."),
                "change": _string("OpenSpec change name."),
                "integration_branch": _string("Integration branch; defaults to the config's."),
            },
            ["loop", "repo", "change"],
        ),
    ),
    "loop_update": (
        loop_update,
        "Record a loop's phase and/or one slice's worktree, branch, status, round, latest commit and verdict, "
        "and/or a handoff document's path.",
        _schema(
            {
                "loop": LOOP_ARG,
                "phase": _string("Loop phase."),
                "slice": SLICE_ARG,
                "worktree": _string("Slice worktree path."),
                "branch": _string("Slice branch."),
                "status": _string("Slice status."),
                "round": {"type": "integer", "description": "Review round."},
                "commit": _string("Latest commit of the slice."),
                "verdict": _string("Latest review verdict (PASS or HOLD)."),
                "handoff": _string("Path of a handoff document; appended to the loop's handoffs (with the slice, if given)."),
            },
            ["loop"],
        ),
    ),
    "loop_end": (
        loop_end,
        "End a loop as done, stopped or failed.",
        _schema(
            {"loop": LOOP_ARG, "status": {"type": "string", "enum": list(END_STATUSES), "description": "Final status."}},
            ["loop", "status"],
        ),
    ),
    "worktree_new": (
        worktree_new,
        "Create a slice worktree and branch gauntlet/<loop>/<slice> from the loop's integration branch, "
        "link the project's shared folders, and record it in the loop's state.",
        _schema({"loop": LOOP_ARG, "slice": SLICE_ARG}, ["loop", "slice"]),
    ),
    "worktree_rm": (
        worktree_rm,
        "Remove a loop's merged slice worktrees and branches (or one slice's); unmerged or dirty ones are kept "
        "and reported.",
        _schema({"loop": LOOP_ARG, "slice": SLICE_ARG}, ["loop"]),
    ),
    "lock_acquire": (
        lock_acquire,
        "Take the merge lock for the loop's repo and integration branch; refused while another loop holds it.",
        _schema({"loop": LOOP_ARG}, ["loop"]),
    ),
    "lock_release": (
        lock_release,
        "Release the merge lock the loop holds.",
        _schema({"loop": LOOP_ARG}, ["loop"]),
    ),
    "config_read": (
        config_read,
        "Read and validate a project's .gauntlet.json: integration branch, shared folders, checks, setup.",
        _schema({"repo": _string("Path of the project (a worktree root).")}, ["repo"]),
    ),
    "status": (
        status,
        "List loops with repo, change, phase, worktrees and merge lock; flag finished loops with leftovers.",
        _schema({}),
    ),
    "task_plan": (
        task_plan,
        "Record or update ordered slice-scoped tasks (t1..tN) with titles and dependencies in loop state.",
        _schema(
            {
                "loop": LOOP_ARG,
                "slice": SLICE_ARG,
                "tasks": {
                    "type": "array",
                    "description": "Ordered list of {id, title, depends_on?} task definitions.",
                },
            },
            ["loop", "slice", "tasks"],
        ),
    ),
    "task_start": (
        task_start,
        "Create an ephemeral task worktree and gauntlet-task/<loop>/<slice>/<task> branch off the slice branch HEAD.",
        _schema(
            {
                "loop": LOOP_ARG,
                "slice": SLICE_ARG,
                "task": TASK_ARG,
                "title": _string("Optional task title."),
            },
            ["loop", "slice", "task"],
        ),
    ),
    "task_update": (
        task_update,
        "Update live status, summary, head_commit, or verdict on a slice task.",
        _schema(
            {
                "loop": LOOP_ARG,
                "slice": SLICE_ARG,
                "task": TASK_ARG,
                "status": {"type": "string", "enum": list(TASK_STATUSES), "description": "Task status."},
                "summary": _string("Short progress summary."),
                "head_commit": _string("Latest task commit SHA."),
                "verdict": _string("Verdict or HOLD gap text."),
            },
            ["loop", "slice", "task"],
        ),
    ),
    "task_merge": (
        task_merge,
        "Merge a task branch --no-ff into its slice branch under a slice merge lock, then remove the task worktree and branch.",
        _schema(
            {
                "loop": LOOP_ARG,
                "slice": SLICE_ARG,
                "task": TASK_ARG,
                "message": _string("Optional merge commit message."),
            },
            ["loop", "slice", "task"],
        ),
    ),
    "task_rm": (
        task_rm,
        "Remove clean, slice-merged task worktrees and branches (or one task's); dirty or unmerged ones are kept and reported.",
        _schema({"loop": LOOP_ARG, "slice": SLICE_ARG, "task": TASK_ARG}, ["loop", "slice"]),
    ),
    "review_check": (
        review_check,
        "Check optional human review gate for a slice against Factory Floor; fails closed when review.gate is human.",
        _schema({"loop": LOOP_ARG, "slice": SLICE_ARG}, ["loop", "slice"]),
    ),
    "gate_record": (
        gate_record,
        "Record a pre-flight eta spec critic verdict (PASS or HOLD with gap) durably under state_dir/gates/.",
        _schema(
            {
                "repo": _string("Path to the project git repository."),
                "change": _string("OpenSpec change name."),
                "verdict": {"type": "string", "enum": list(GATE_VERDICTS), "description": "Gate verdict (PASS or HOLD)."},
                "prd": _string("Optional PRD path."),
                "gap": _string("Verbatim HOLD gap (required when verdict is HOLD)."),
            },
            ["repo", "change", "verdict"],
        ),
    ),
}

_JSON_TYPES = {"string": str, "integer": int, "object": dict, "array": list}


class InvalidParams(Exception):
    pass


def _check_arguments(name, args):
    """Validate tool arguments against the tool's input schema; null values count as absent."""
    if not isinstance(name, str) or name not in TOOLS:
        raise InvalidParams("unknown tool %r" % (name,))
    if not isinstance(args, dict):
        raise InvalidParams("arguments must be an object")
    schema = TOOLS[name][2]
    args = {key: value for key, value in args.items() if value is not None}
    for key in schema["required"]:
        if key not in args:
            raise InvalidParams("%s: missing required argument %r" % (name, key))
    for key, value in args.items():
        spec = schema["properties"].get(key)
        if spec is None:
            raise InvalidParams("%s: unknown argument %r" % (name, key))
        kind = _JSON_TYPES[spec["type"]]
        if not isinstance(value, kind) or isinstance(value, bool):
            raise InvalidParams("%s: argument %r must be a %s" % (name, key, spec["type"]))
        if "enum" in spec and value not in spec["enum"]:
            raise InvalidParams("%s: argument %r must be one of %s" % (name, key, ", ".join(spec["enum"])))
    return args


def call_tool(name, args):
    """Validate and run a tool; returns its result dict or raises GauntletError / InvalidParams."""
    args = _check_arguments(name, args)
    return TOOLS[name][0](**args)


def _dump(value):
    return json.dumps(value, indent=2)


def _mcp_result(message_id, result):
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def _mcp_error(message_id, code, text):
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": text}}


def handle_message(message):
    """Answer one JSON-RPC message; returns the reply dict, or None for notifications and responses."""
    if not isinstance(message, dict) or not isinstance(message.get("method"), str):
        if isinstance(message, dict) and "method" not in message and ("result" in message or "error" in message):
            return None
        return _mcp_error(message.get("id") if isinstance(message, dict) else None, -32600, "Invalid Request")
    if "id" not in message:
        return None
    message_id, method = message["id"], message["method"]
    params = message.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _mcp_error(message_id, -32602, "Invalid params: params must be an object")
    if method == "initialize":
        return _mcp_result(
            message_id,
            {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "gauntlet", "version": VERSION},
            },
        )
    if method == "ping":
        return _mcp_result(message_id, {})
    if method == "tools/list":
        tools = [{"name": n, "description": d, "inputSchema": s} for n, (_, d, s) in TOOLS.items()]
        return _mcp_result(message_id, {"tools": tools})
    if method == "tools/call":
        try:
            result, is_error = call_tool(params.get("name"), params.get("arguments") or {}), False
        except InvalidParams as exc:
            return _mcp_error(message_id, -32602, str(exc))
        except GauntletError as exc:
            result, is_error = exc.to_dict(), True
        except Exception as exc:  # a bug, not a refusal: report it without killing the server
            return _mcp_error(message_id, -32603, "internal error: %s: %s" % (type(exc).__name__, exc))
        return _mcp_result(message_id, {"content": [{"type": "text", "text": _dump(result)}], "isError": is_error})
    return _mcp_error(message_id, -32601, "Method not found: %s" % method)


def serve(stdin, stdout):
    """MCP stdio loop: one JSON-RPC message per line in (stdin is binary), one per line out.

    Each line is decoded as UTF-8 inside the parse step, so invalid bytes get -32700 like bad JSON.
    """
    for line in iter(stdin.readline, b""):
        if not line.strip():
            continue
        try:
            message = json.loads(line.decode("utf-8"))
        except ValueError:  # includes UnicodeDecodeError
            reply = _mcp_error(None, -32700, "Parse error")
        else:
            reply = handle_message(message)
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()


def build_parser():
    """argparse CLI; each leaf subcommand sets `tool` and its arguments use the tool's argument names."""
    parser = argparse.ArgumentParser(prog="gauntlet", description="Gauntlet loops, worktrees, locks and status.")
    commands = parser.add_subparsers(dest="command", metavar="command")
    commands.required = True

    def leaf(group, name, tool, text):
        sub = group.add_parser(name, help=text, description=text)
        sub.set_defaults(tool=tool)
        return sub

    def group(name, text):
        sub = commands.add_parser(name, help=text, description=text).add_subparsers(dest="action", metavar="action")
        sub.required = True
        return sub

    leaf(commands, "status", "status", "List loops, worktrees and locks.")

    worktree = group("worktree", "Create or remove slice worktrees.")
    sub = leaf(worktree, "new", "worktree_new", "Create a slice worktree and branch.")
    sub.add_argument("loop")
    sub.add_argument("slice")
    sub = leaf(worktree, "rm", "worktree_rm", "Remove a loop's (or one slice's) merged worktrees.")
    sub.add_argument("loop")
    sub.add_argument("slice", nargs="?")

    lock = group("lock", "Take or release a merge lock.")
    leaf(lock, "acquire", "lock_acquire", "Take the loop's merge lock.").add_argument("loop")
    leaf(lock, "release", "lock_release", "Release the loop's merge lock.").add_argument("loop")

    loop = group("loop", "Register, update and end loops.")
    sub = leaf(loop, "start", "loop_start", "Register a running loop.")
    sub.add_argument("loop")
    sub.add_argument("--repo", required=True, help="integration worktree")
    sub.add_argument("--change", required=True, help="OpenSpec change")
    sub.add_argument("--integration-branch", dest="integration_branch", help="defaults to .gauntlet.json's")
    sub = leaf(loop, "update", "loop_update", "Record a loop's phase or a slice's fields.")
    sub.add_argument("loop")
    for name in ("phase", "slice", "worktree", "branch", "status", "commit", "verdict", "handoff"):
        sub.add_argument("--" + name)
    sub.add_argument("--round", type=int)
    sub = leaf(loop, "end", "loop_end", "End a loop.")
    sub.add_argument("loop")
    sub.add_argument("status", choices=END_STATUSES)

    leaf(commands, "config", "config_read", "Read and validate a project's .gauntlet.json.").add_argument("repo")

    task = group("task", "Plan, start, update, merge and remove slice-scoped tasks (t1..tN).")
    sub = leaf(task, "plan", "task_plan", "Record ordered tasks for a slice.")
    sub.add_argument("loop")
    sub.add_argument("slice")
    src = sub.add_mutually_exclusive_group(required=True)
    src.add_argument("--tasks-json", dest="tasks_json", help="JSON array of {id, title, depends_on?} tasks.")
    src.add_argument("--file", dest="tasks_file", help="Path to JSON file containing task array.")

    sub = leaf(task, "start", "task_start", "Create an ephemeral task worktree and branch.")
    sub.add_argument("loop")
    sub.add_argument("slice")
    sub.add_argument("task")
    sub.add_argument("--title")

    sub = leaf(task, "update", "task_update", "Update live status or metadata on a task.")
    sub.add_argument("loop")
    sub.add_argument("slice")
    sub.add_argument("task")
    sub.add_argument("--status")
    sub.add_argument("--summary")
    sub.add_argument("--head-commit", dest="head_commit")
    sub.add_argument("--verdict")

    sub = leaf(task, "merge", "task_merge", "Merge a task branch --no-ff into its slice branch and clean up.")
    sub.add_argument("loop")
    sub.add_argument("slice")
    sub.add_argument("task")
    sub.add_argument("--message")

    sub = leaf(task, "rm", "task_rm", "Remove clean merged task worktrees and branches.")
    sub.add_argument("loop")
    sub.add_argument("slice")
    sub.add_argument("task", nargs="?")

    review = group("review", "Query optional human review gate status.")
    sub = leaf(review, "check", "review_check", "Check human review gate for a slice.")
    sub.add_argument("loop")
    sub.add_argument("slice")

    gate = group("gate", "Record pre-flight spec critic gate verdicts.")
    sub = leaf(gate, "record", "gate_record", "Record an eta PASS or HOLD verdict for a change.")
    sub.add_argument("repo")
    sub.add_argument("change")
    sub.add_argument("verdict")
    sub.add_argument("--prd")
    sub.add_argument("--gap")
    return parser


def run_cli(argv):
    """Run one CLI command: the tool's result as indented JSON on stdout, or its error on stderr (exit 1)."""
    namespace = vars(build_parser().parse_args(argv))
    tool = namespace.pop("tool")
    args = {key: value for key, value in namespace.items() if key not in ("command", "action")}
    try:
        if tool == "task_plan":
            raw_json = args.pop("tasks_json", None)
            tasks_file = args.pop("tasks_file", None)
            if tasks_file is not None:
                try:
                    with open(tasks_file, encoding="utf-8") as f:
                        raw_json = f.read()
                except OSError as exc:
                    raise GauntletError("invalid_task", "could not read tasks file %s: %s" % (tasks_file, exc))
            try:
                args["tasks"] = json.loads(raw_json)
            except (TypeError, ValueError) as exc:
                raise GauntletError("invalid_task", "tasks JSON is invalid: %s" % exc)
        result = call_tool(tool, args)
    except InvalidParams as exc:
        msg = str(exc)
        err = GauntletError("invalid_status" if ("status" in msg or "verdict" in msg) else "invalid_id", msg)
        sys.stderr.write(_dump(err.to_dict()) + "\n")
        return 1
    except GauntletError as exc:
        sys.stderr.write(_dump(exc.to_dict()) + "\n")
        return 1
    sys.stdout.write(_dump(result) + "\n")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        serve(sys.stdin.buffer, sys.stdout)
        return 0
    return run_cli(argv)


if __name__ == "__main__":
    sys.exit(main())
