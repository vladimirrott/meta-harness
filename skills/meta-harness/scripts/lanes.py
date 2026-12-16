#!/usr/bin/env python3
"""lanes.py: lane ledger, overlap check, path audit and Codex launcher for parallel agent lanes.

One main thread splits work into lanes. Each lane owns write paths and may claim shared
resources. This script keeps the ledger (a JSON file) and enforces the parts a prompt
cannot: lanes never overlap, a lane touches only its own paths, a lane is integrated
only after an audit of its current tree, and a Codex run uses a forced sandbox.

Standard library only. POSIX only (it takes an flock on the ledger).
"""

from __future__ import annotations

import argparse
import fnmatch
import functools
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    sys.exit("lanes: this script needs POSIX file locking (fcntl); run it on Linux or macOS")

VERSION = 1
ENGINES = ("claude", "codex", "main")
STATES = ("planned", "running", "reported", "integrated", "failed", "dropped")
TRANSITIONS = {
    "planned": {"running", "dropped"},
    "running": {"reported", "failed", "dropped"},
    "reported": {"integrated", "running", "failed", "dropped"},
    "failed": {"running", "dropped"},
    "integrated": set(),
    "dropped": set(),
}
LIVE = ("planned", "running", "reported", "failed")  # lanes that still hold paths and claims
LANE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
WILD = frozenset("*?[")
REPO_ENV = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PREFIX",
)


class LaneError(Exception):
    """A refusal the user should read; main() prints it and exits 1."""


# ---------------------------------------------------------------- globs


def normalize_glob(glob: str) -> str:
    g = glob.strip()
    if not g:
        raise LaneError("empty path glob")
    if g.startswith("/") or "\\" in g:
        raise LaneError(f"path glob must be relative with forward slashes: {glob!r}")
    parts = [p for p in g.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise LaneError(f"path glob escapes the repository: {glob!r}")
    if not parts:
        raise LaneError(f"path glob names nothing: {glob!r}")
    out = "/".join(parts)
    return out + "/**" if g.endswith("/") else out


@functools.lru_cache(maxsize=None)
def _match(parts: tuple, pats: tuple) -> bool:
    if not pats:
        return not parts
    pat = pats[0]
    if pat == "**":
        return _match(parts, pats[1:]) or (bool(parts) and _match(parts[1:], pats))
    if not parts:
        return False
    return fnmatch.fnmatchcase(parts[0], pat) and _match(parts[1:], pats[1:])


def path_matches(path: str, glob: str) -> bool:
    """True when `path` matches `glob`. `*` stays inside one component, `**` spans components."""
    return _match(tuple(path.split("/")), tuple(normalize_glob(glob).split("/")))


def _has_wild(s: str) -> bool:
    return any(c in WILD for c in s)


def _literal_prefix(s: str) -> str:
    for i, c in enumerate(s):
        if c in WILD:
            return s[:i]
    return s


def _literal_suffix(s: str) -> str:
    for i in range(len(s) - 1, -1, -1):
        if s[i] in "*?]":
            return s[i + 1:]
    return s


def _component_overlap(p: str, q: str) -> bool:
    pw, qw = _has_wild(p), _has_wild(q)
    if not pw and not qw:
        return p == q
    if not pw:
        return fnmatch.fnmatchcase(p, q)
    if not qw:
        return fnmatch.fnmatchcase(q, p)
    pp, qp = _literal_prefix(p), _literal_prefix(q)
    if not (pp.startswith(qp) or qp.startswith(pp)):
        return False
    ps, qs = _literal_suffix(p), _literal_suffix(q)
    return ps.endswith(qs) or qs.endswith(ps)


@functools.lru_cache(maxsize=None)
def _overlap(a: tuple, b: tuple) -> bool:
    if not a:
        return all(x == "**" for x in b)
    if not b:
        return all(x == "**" for x in a)
    if a[0] == "**":
        return _overlap(a[1:], b) or _overlap(a, b[1:])
    if b[0] == "**":
        return _overlap(a, b[1:]) or _overlap(a[1:], b)
    return _component_overlap(a[0], b[0]) and _overlap(a[1:], b[1:])


def glob_overlap(a: str, b: str) -> bool:
    """True when some path could match both globs. Errs toward True when unsure."""
    return _overlap(tuple(normalize_glob(a).split("/")), tuple(normalize_glob(b).split("/")))


# ---------------------------------------------------------------- git


def _git_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in REPO_ENV}


def _run_git(prefix: list, args, text: bool, check: bool, cwd=None, extra_env=None):
    try:
        proc = subprocess.run([*prefix, *args], capture_output=True, env={**_git_env(), **(extra_env or {})}, cwd=cwd)
    except FileNotFoundError:
        raise LaneError("git is not installed or not on PATH")
    if check and proc.returncode != 0:
        raise LaneError(f"git {' '.join(args)} failed: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout.decode(errors="replace").strip() if text else proc.stdout


def git(repo, *args: str, text: bool = True, check: bool = True):
    """Run git in the repository the ledger names. Only for the trusted repository."""
    return _run_git(["git", "-C", str(repo)], args, text, check)


def worktree_admin(repo: Path, wt: Path) -> Path:
    """The repository's own admin directory for a lane worktree.

    A lane can write its worktree, including the `.git` link file in it. Git run inside a directory
    whose `.git` the lane controls executes what that gitdir's config names (fsmonitor, hooks). So
    audit reads the worktree through the admin directory found in the trusted repository, and only
    when the link in the worktree is a plain file that points back at it.
    """
    dotgit = wt / ".git"
    if dotgit.is_symlink() or not dotgit.is_file():
        raise LaneError(f"{dotgit} is not a plain file: the lane replaced its worktree link, so git is not run there")
    common = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    admin_root = common / "worktrees"
    me = dotgit.resolve()
    found = None
    if admin_root.is_dir():
        for cand in sorted(admin_root.iterdir()):
            try:
                if Path((cand / "gitdir").read_text().strip()).resolve() == me:
                    found = cand
                    break
            except OSError:
                continue
    if found is None:
        raise LaneError(f"{wt} is not a linked worktree of {repo}")
    pointer = dotgit.read_text().strip()
    if not pointer.startswith("gitdir:") or Path(pointer[len("gitdir:"):].strip()).resolve() != found.resolve():
        raise LaneError(f"the .git link in {wt} does not point at {found}: refusing to run git there")
    return found


def lane_git(repo: Path, wt: Path, *args: str, text: bool = True):
    """Run a read-only git command on a lane worktree through its trusted admin directory."""
    admin = worktree_admin(repo, wt)
    prefix = [
        "git", "--git-dir", str(admin), "--work-tree", str(wt),
        "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}",
    ]
    # A lane's .gitattributes can name a filter that only the user's own config defines, and git runs
    # that filter's command on the lane's files. Read the worktree without the user and system config.
    isolated = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return _run_git(prefix, args, text, True, cwd=str(wt), extra_env=isolated)


# A lane controls the config of any repository it nests in its worktree. A dirty-submodule check runs
# git inside it, and that git runs the clean filters the submodule's config names. `dirty` keeps the
# recorded submodule commit in the diff and never opens the submodule's work tree.
SUBMODULES = "--ignore-submodules=dirty"


def _split_z(raw: str) -> list:
    return [p for p in raw.split("\0") if p]


# ---------------------------------------------------------------- ledger


def ledger_path(arg) -> Path:
    raw = arg or os.environ.get("META_HARNESS_LEDGER") or ".meta-harness/lanes.json"
    return Path(raw).expanduser().resolve()


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        raise LaneError(f"no ledger at {path}; run `lanes.py init` first")
    except json.JSONDecodeError as exc:
        raise LaneError(f"ledger {path} is not valid JSON: {exc}")
    if data.get("version") != VERSION:
        raise LaneError(f"ledger {path} has version {data.get('version')!r}, expected {VERSION}")
    return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".lanes-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        with_suppress_unlink(tmp)
        raise


def with_suppress_unlink(p: str) -> None:
    try:
        os.unlink(p)
    except OSError:
        pass


class locked:
    """Exclusive lock on <ledger>.lock for one read-modify-write."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(str(self.path) + ".lock", "w")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def update(path: Path, fn):
    """Load, apply fn(data), save, all under the lock. Returns fn's result."""
    with locked(path):
        data = _load(path)
        result = fn(data)
        _write(path, data)
        return result


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def lane_of(data: dict, lane_id: str) -> dict:
    try:
        return data["lanes"][lane_id]
    except KeyError:
        raise LaneError(f"no lane {lane_id!r} in the ledger")


# ---------------------------------------------------------------- commands


def cmd_init(args, path: Path) -> int:
    if path.exists():
        raise LaneError(f"ledger exists at {path}; delete it deliberately or pick another --ledger")
    repo = Path(args.repo).expanduser().resolve()
    top = git(repo, "rev-parse", "--show-toplevel")
    if Path(top).resolve() != repo:
        raise LaneError(f"{repo} is not the top of a git repository (top is {top})")
    base = git(repo, "rev-parse", "--verify", f"{args.base}^{{commit}}")
    for pattern in args.forbid_message:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise LaneError(f"bad --forbid-message regex {pattern!r}: {exc}")
    root = Path(args.worktree_root).expanduser().resolve() if args.worktree_root else repo.parent / f"{repo.name}.lanes"
    data = {
        "version": VERSION,
        "repo": str(repo),
        "base": base,
        "worktree_root": str(root),
        "protected": [normalize_glob(g) for g in args.protected],
        "forbid_message": list(args.forbid_message),
        "caps": {"claude": args.max_claude, "codex": args.max_codex},
        "created": now(),
        "lanes": {},
    }
    with locked(path):
        if path.exists():
            raise LaneError(f"ledger exists at {path}")
        _write(path, data)
    print(f"ledger {path}\nrepo {repo}\nbase {base}")
    return 0


def cmd_add(args, path: Path) -> int:
    if not LANE_ID.match(args.lane):
        raise LaneError(f"bad lane id {args.lane!r}: use lowercase letters, digits and dashes (max 31)")
    own = [normalize_glob(g) for g in args.own]
    if not own and args.engine != "main":
        raise LaneError("a worker lane must own at least one path (--own)")

    def apply(data):
        if args.lane in data["lanes"]:
            raise LaneError(f"lane {args.lane!r} already exists")
        if args.engine != "main":
            for g in own:
                for prot in data["protected"]:
                    if glob_overlap(g, prot):
                        raise LaneError(
                            f"lane {args.lane!r} would own {g!r}, which overlaps protected {prot!r}; "
                            "the main thread owns protected paths"
                        )
        data["lanes"][args.lane] = {
            "engine": args.engine,
            "own": own,
            "claims": list(args.claim),
            "proof": args.proof,
            "issue": args.issue,
            "state": "planned",
            "note": args.note or "",
            "branch": None,
            "worktree": None,
            "pid": None,
            "agent": None,
            "run_dir": None,
            "audit": None,
            "added": now(),
        }

    update(path, apply)
    print(f"added lane {args.lane} ({args.engine}) owning {', '.join(own) or '-'}")
    return 0


def _problems(data: dict) -> list:
    """(lane ids, message) for every overlap, protected path and shared claim among live lanes."""
    live = {k: v for k, v in data["lanes"].items() if v["state"] in LIVE}
    problems = []
    ids = list(live)
    for i, a in enumerate(ids):
        la = live[a]
        if la["engine"] != "main":
            for g in la["own"]:
                for prot in data["protected"]:
                    if glob_overlap(g, prot):
                        problems.append(((a,), f"protected: lane {a} owns {g!r}, which overlaps protected {prot!r}"))
        for b in ids[i + 1:]:
            lb = live[b]
            for ga in la["own"]:
                for gb in lb["own"]:
                    if glob_overlap(ga, gb):
                        problems.append(((a, b), f"overlap: lane {a} ({ga}) and lane {b} ({gb}) can touch the same path"))
            for claim in sorted(set(la["claims"]) & set(lb["claims"])):
                problems.append(((a, b), f"claim: {claim} is claimed by lane {a} and lane {b}"))
    return problems


def _refuse_conflicts(data: dict, lane_id: str) -> None:
    mine = [text for lanes_, text in _problems(data) if lane_id in lanes_]
    if mine:
        raise LaneError("lane " + repr(lane_id) + " conflicts with another live lane; fix the ledger first:\n" + "\n".join(mine))


def cmd_check(args, path: Path) -> int:
    data = _load(path)
    if not any(v["state"] in LIVE for v in data["lanes"].values()):
        raise LaneError("no lanes to check: add lanes first (an empty ledger proves nothing)")
    problems = [text for _, text in _problems(data)]
    live = [v for v in data["lanes"].values() if v["state"] in LIVE]
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    print(f"ok: {len(live)} lanes, no overlapping paths, no shared claims")
    return 0


def _worktree_of(lane: dict, lane_id: str) -> Path:
    wt = lane.get("worktree")
    if not wt:
        raise LaneError(f"lane {lane_id!r} has no worktree recorded; run `lanes.py start {lane_id}` or `set --worktree`")
    p = Path(wt)
    if not p.is_dir():
        raise LaneError(f"worktree {p} of lane {lane_id!r} does not exist")
    return p


def cmd_start(args, path: Path) -> int:
    def apply(data):
        lane = lane_of(data, args.lane)
        if lane["state"] != "planned" or lane["worktree"]:
            raise LaneError(f"lane {args.lane!r} was already started (state {lane['state']}, worktree {lane['worktree']})")
        _refuse_conflicts(data, args.lane)
        repo = Path(data["repo"])
        wt = Path(data["worktree_root"]) / f"{repo.name}-{args.lane}"
        if wt.exists():
            raise LaneError(f"{wt} already exists")
        wt.parent.mkdir(parents=True, exist_ok=True)
        branch = f"lane/{args.lane}"
        git(repo, "worktree", "add", "-b", branch, str(wt), data["base"])
        lane["worktree"], lane["branch"] = str(wt), branch
        return wt, branch

    wt, branch = update(path, apply)
    if any(str(wt).startswith(t.rstrip("/") + "/") for t in ("/tmp", "/var/tmp", tempfile.gettempdir())):
        print(
            f"warning: {wt} is under a temp directory, which a Codex workspace-write sandbox leaves writable; "
            "use a --worktree-root outside /tmp for real work",
            file=sys.stderr,
        )
    print(f"worktree {wt}\nbranch {branch}")
    return 0


def _merge_base(repo: Path, wt: Path, base: str) -> str:
    return lane_git(repo, wt, "merge-base", "HEAD", base)


def _changes(repo: Path, wt: Path, mb: str):
    """(tracked paths, untracked paths) a lane changed since the merge base.

    Tracked paths are the union of what the commits changed, what each single commit touched (so a
    stray file that a later commit or the working tree undoes still shows), and what is staged or
    modified now. The commits are what gets integrated, so they count even when the tree looks clean.
    """
    flags = ("--name-only", "--no-renames", "--no-ext-diff", "--no-textconv", SUBMODULES, "-z")
    committed = _split_z(lane_git(repo, wt, "diff", *flags, mb, "HEAD"))
    dirty = _split_z(lane_git(repo, wt, "diff", *flags, "HEAD"))
    # the index is what a plain `git commit` would take: a change staged and then restored on disk
    # shows in neither the work tree diff nor the untracked list
    staged = _split_z(lane_git(repo, wt, "diff", "--cached", *flags, "HEAD"))
    # -m: a merge commit lists what it changed against each parent, so an evil merge cannot hide a path
    per_commit = _split_z(lane_git(repo, wt, "log", "-m", "--no-renames", "--name-only", "-z", "--format=", f"{mb}..HEAD"))
    untracked = _split_z(lane_git(repo, wt, "ls-files", "--others", "--exclude-standard", "-z"))
    return sorted(set(committed) | set(dirty) | set(staged) | set(per_commit)), untracked


def _hidden_paths(repo: Path, wt: Path) -> list:
    """Paths whose index flag makes git skip them: assume-unchanged (lower case) or skip-worktree (S)."""
    out = []
    for entry in _split_z(lane_git(repo, wt, "ls-files", "-v", "-z")):
        if entry[:1] != "H":
            out.append(entry[2:])
    return sorted(out)


def fingerprint(repo: Path, wt: Path, mb: str) -> str:
    h = hashlib.sha256()
    h.update(lane_git(repo, wt, "rev-parse", "HEAD").encode())
    h.update(b"\0")
    h.update(lane_git(repo, wt, "diff", "--binary", "--no-renames", "--no-ext-diff", "--no-textconv", SUBMODULES, mb, text=False))
    h.update(b"\0staged\0")
    h.update(lane_git(repo, wt, "diff", "--cached", "--binary", "--no-renames", "--no-ext-diff", "--no-textconv", SUBMODULES, "HEAD", text=False))
    h.update(b"\0hidden\0" + "\0".join(_hidden_paths(repo, wt)).encode())
    for rel in sorted(_split_z(lane_git(repo, wt, "ls-files", "--others", "--exclude-standard", "-z"))):
        h.update(b"\0" + rel.encode() + b"\0")
        full = wt / rel
        if full.is_symlink():
            h.update(b"L" + os.readlink(full).encode())
        else:
            h.update(hashlib.sha256(full.read_bytes()).digest())
    return h.hexdigest()


def _pid_alive(pid) -> bool:
    if not isinstance(pid, int) or pid <= 0:  # kill(0) signals our own process group and always succeeds
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def cmd_audit(args, path: Path) -> int:
    data = _load(path)
    lane = lane_of(data, args.lane)
    wt = _worktree_of(lane, args.lane)
    if _pid_alive(lane.get("pid")):
        raise LaneError(f"lane {args.lane!r} is still running (pid {lane['pid']}): stop it, then audit")
    repo, base = Path(data["repo"]), data["base"]
    mb = _merge_base(repo, wt, base)
    fp_before = fingerprint(repo, wt, mb)
    tracked, untracked = _changes(repo, wt, mb)
    files = sorted(set(tracked) | set(untracked))
    violations = []
    if not files:
        violations.append("no changes found in the lane worktree; an empty lane is not a result")
    for hidden in _hidden_paths(repo, wt):
        violations.append(f"index flag hides changes to {hidden}: clear assume-unchanged and skip-worktree flags")
    for f in files:
        if lane["engine"] != "main" and any(path_matches(f, g) for g in data["protected"]):
            violations.append(f"protected path touched: {f}")
        elif not any(path_matches(f, g) for g in lane["own"]):
            violations.append(f"outside owned paths: {f}")
    patterns = [re.compile(p, re.IGNORECASE) for p in data["forbid_message"]]
    if patterns:
        log = lane_git(repo, wt, "log", "--format=%H%x1f%B%x00", f"{mb}..HEAD")
        for entry in (e for e in log.split("\0") if e.strip()):
            sha, _, body = entry.strip().partition("\x1f")
            for pat in patterns:
                if pat.search(body):
                    violations.append(f"commit {sha[:10]} message matches forbidden pattern {pat.pattern!r}")
    stale = mb != base
    fp_after = fingerprint(repo, wt, mb)
    if fp_after != fp_before:
        violations.append("the worktree changed while it was audited; stop the lane and audit again")

    def apply(d):
        d["lanes"][args.lane]["audit"] = {
            "ok": not violations,
            "fingerprint": fp_after,
            "files": files,
            "stale_base": stale,
            "violations": violations,
            "at": now(),
        }

    update(path, apply)
    if violations:
        print("\n".join(violations), file=sys.stderr)
        return 1
    if stale:
        print(
            f"warning: stale base: lane started from {mb[:10]}, ledger base is {base[:10]}; "
            "the diff is taken against the merge base"
        )
    print(f"audit ok: {len(files)} files")
    for f in files:
        print(f"  {f}")
    return 0


def _running_count(data: dict, engine: str) -> int:
    return sum(1 for v in data["lanes"].values() if v["engine"] == engine and v["state"] == "running")


def _unapplied(repo: Path, wt: Path) -> list:
    """Lane commits that the repository's HEAD does not hold, by patch id (`git cherry`)."""
    head = lane_git(repo, wt, "rev-parse", "HEAD")
    return [ln[2:12] for ln in git(repo, "cherry", "HEAD", head).splitlines() if ln.startswith("+")]


def _transition(data: dict, lane_id: str, new: str, allow_unapplied: str = "") -> None:
    lane = lane_of(data, lane_id)
    old = lane["state"]
    if new == old:
        return
    if new not in TRANSITIONS[old]:
        raise LaneError(f"lane {lane_id!r}: cannot go from {old} to {new}")
    if new == "running":
        cap = data["caps"].get(lane["engine"])
        if cap is not None and _running_count(data, lane["engine"]) >= cap:
            raise LaneError(
                f"cap reached: {cap} {lane['engine']} lanes already running; "
                f"finish or drop one before starting {lane_id!r}"
            )
    if new == "integrated" and lane["engine"] != "main":
        audit = lane.get("audit")
        if not audit or not audit.get("ok"):
            raise LaneError(f"lane {lane_id!r} has no passing audit; run `lanes.py audit {lane_id}` first")
        wt = _worktree_of(lane, lane_id)
        repo = Path(data["repo"])
        if fingerprint(repo, wt, _merge_base(repo, wt, data["base"])) != audit["fingerprint"]:
            raise LaneError(f"lane {lane_id!r} changed since its audit; audit it again before integrating")
        if lane_git(repo, wt, "status", "--porcelain", "--untracked-files=all", SUBMODULES):
            raise LaneError(f"lane {lane_id!r} has uncommitted work: commit it in the lane, audit, and apply the commits first")
        pending = _unapplied(repo, wt)
        if pending and not allow_unapplied:
            raise LaneError(
                f"lane {lane_id!r} has commits not applied to {repo.name} HEAD ({', '.join(pending)}): "
                "cherry-pick them first, or pass --allow-unapplied REASON"
            )
        if pending:
            lane["unapplied_ok"] = allow_unapplied
    lane["state"] = new


def cmd_set(args, path: Path) -> int:
    def apply(data):
        lane = lane_of(data, args.lane)
        lane["evidence"] = [*lane.get("evidence", []), *args.evidence]
        if args.state == "integrated" and not lane["evidence"]:
            raise LaneError(
                f"lane {args.lane!r} has no evidence: pass --evidence with the command, exit code, selected count and SHA"
            )
        if args.state:
            _transition(data, args.lane, args.state, args.allow_unapplied or "")
        if args.note is not None:
            lane["note"] = args.note
        if args.pid is not None:
            lane["pid"] = args.pid
        if args.agent is not None:
            lane["agent"] = args.agent
        if args.worktree is not None:
            lane["worktree"] = str(Path(args.worktree).expanduser().resolve())
        if args.branch is not None:
            lane["branch"] = args.branch
        return lane["state"]

    state = update(path, apply)
    print(f"lane {args.lane}: {state}")
    return 0


def cmd_clean(args, path: Path) -> int:
    def apply(data):
        lane = lane_of(data, args.lane)
        if lane["state"] not in ("integrated", "dropped", "failed") and not args.force:
            raise LaneError(f"lane {args.lane!r} is {lane['state']}; clean only integrated, dropped or failed lanes (or pass --force)")
        repo = Path(data["repo"])
        wt = lane.get("worktree")
        if wt and Path(wt).exists():
            git(repo, "worktree", "remove", "--force", wt)
        git(repo, "worktree", "prune")
        if lane.get("branch") and git(repo, "branch", "--list", lane["branch"]):
            git(repo, "branch", "-D", lane["branch"])
        if wt and Path(wt).exists():
            raise LaneError(f"worktree {wt} is still on disk after removal")
        lane["worktree"], lane["branch"] = None, None
        return wt

    wt = update(path, apply)
    print(f"cleaned lane {args.lane} ({wt or 'no worktree'})")
    return 0


def cmd_status(args, path: Path) -> int:
    data = _load(path)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    rows = [("lane", "engine", "state", "own", "claims", "worktree")]
    for lid, lane in data["lanes"].items():
        rows.append((lid, lane["engine"], lane["state"], ",".join(lane["own"]), ",".join(lane["claims"]) or "-", lane["worktree"] or "-"))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())
    print(f"base {data['base'][:12]}  caps {data['caps']}")
    return 0


HARNESS_FOOTER = """

---
## Harness rules (added by lanes.py; they win over the brief where they differ)
- Work only inside this worktree: {wt} (branch {branch}, ledger base {base}).
- Edit only files matching: {own}. Never touch: {protected}. If the task seems to need another file,
  decide how to stay inside your paths, record the decision, and continue.
- This run cannot ask questions. When the brief leaves a choice open, never stop to ask: decide,
  then list the decision under "Decisions" in your final report.
- Do not commit, push, merge, open issues or comments, or message anyone. Leave changes in the worktree.
- Keep scratch files under {scratch}. Do not write to /tmp.
- Write your final report in {lang}. State exact test counts and every command you ran. Do not claim
  a check passed that you did not run.
"""


def _tail(path: Path, n: int = 3, limit: int = 400) -> str:
    try:
        lines = [ln.strip() for ln in path.read_text(errors="replace").splitlines() if ln.strip()]
    except OSError:
        return ""
    return " | ".join(lines[-n:])[-limit:]


def cmd_run_codex(args, path: Path) -> int:
    lane_of(_load(path), args.lane)
    run_dir = path.parent / "runs" / args.lane
    run_dir.mkdir(parents=True, exist_ok=True)
    # A lane already in state running makes `running` a no-op transition, so two run-codex calls would
    # share one worktree and one log. The run holds this lock from before it clears the log until it ends.
    with open(run_dir / ".lock", "w") as held:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise LaneError(f"a run of lane {args.lane!r} is already in progress") from None
        return _run_codex(args, path)


def _run_codex(args, path: Path) -> int:
    data = _load(path)
    lane = lane_of(data, args.lane)
    if lane["engine"] != "codex":
        raise LaneError(f"lane {args.lane!r} has engine {lane['engine']!r}; run-codex needs engine codex")
    wt = _worktree_of(lane, args.lane)
    codex = args.codex_bin or shutil.which("codex")
    if not codex or not os.access(codex, os.X_OK):
        raise LaneError("codex binary not found or not executable; pass --codex-bin")
    brief = Path(args.brief).expanduser()
    if not brief.is_file():
        raise LaneError(f"brief {brief} does not exist")
    brief_text = brief.read_text()

    run_dir = path.parent / "runs" / args.lane
    scratch = run_dir / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    for name in ("log.txt", "last.txt", "rc"):
        with_suppress_unlink(str(run_dir / name))
    prompt = run_dir / "prompt.md"
    prompt.write_text(
        brief_text
        + HARNESS_FOOTER.format(
            wt=wt,
            branch=lane["branch"],
            base=data["base"][:12],
            own=", ".join(lane["own"]),
            protected=", ".join(data["protected"]) or "(none)",
            scratch=scratch,
            lang=args.lang,
        )
    )
    last, log, rc_file = run_dir / "last.txt", run_dir / "log.txt", run_dir / "rc"

    def start(d):
        _refuse_conflicts(d, args.lane)
        _transition(d, args.lane, "running")
        d["lanes"][args.lane]["run_dir"] = str(run_dir)

    update(path, start)  # raises on cap or bad transition, before codex starts

    model = args.model or os.environ.get("META_HARNESS_CODEX_MODEL")
    effort = args.effort or os.environ.get("META_HARNESS_CODEX_EFFORT")
    cmd = [codex, "exec"]
    if model:
        cmd += ["-m", model]
    if effort:
        cmd += ["-c", f"model_reasoning_effort={effort}"]
    cmd += ["--sandbox", "workspace-write", "-C", str(wt), "-o", str(last), "--add-dir", str(scratch)]
    for extra in args.add_dir:
        cmd += ["--add-dir", extra]
    cmd.append("-")

    timed_out = False
    rc = -1
    with open(prompt, "rb") as stdin, open(log, "wb") as out:
        try:
            # workspace-write leaves /tmp and $TMPDIR writable: point TMPDIR at the lane scratch dir
            env = dict(os.environ, TMPDIR=str(scratch))
            proc = subprocess.Popen(
                cmd, stdin=stdin, stdout=out, stderr=subprocess.STDOUT, cwd=str(wt), env=env, start_new_session=True
            )
        except OSError as exc:
            update(path, lambda d: (_transition(d, args.lane, "failed"), d["lanes"][args.lane].update(note=f"could not start codex: {exc}")))
            raise LaneError(f"could not start codex: {exc}")
        update(path, lambda d: d["lanes"][args.lane].update(pid=proc.pid))
        try:
            rc = proc.wait(timeout=args.timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    break
                try:
                    proc.wait(timeout=5)
                    break
                except subprocess.TimeoutExpired:
                    continue
    rc_file.write_text(f"{rc}\n")

    last_text = last.read_text(errors="replace").strip() if last.exists() else ""
    reason = None
    if timed_out:
        reason = f"timeout after {args.timeout}s"
    elif rc != 0:
        reason = f"rc={rc}; log tail: {_tail(log)}"
    elif not last_text:
        reason = f"empty last message (rc=0); log tail: {_tail(log)}"
    state = "failed" if reason else "reported"

    def finish(d):
        _transition(d, args.lane, state)
        d["lanes"][args.lane]["pid"] = None
        if reason:
            d["lanes"][args.lane]["note"] = reason

    update(path, finish)
    print(f"lane {args.lane}: {state}\nlast message {last}\nlog {log}")
    if reason:
        print(f"failure: {reason}", file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------- cli


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lanes.py", description=__doc__.split("\n\n")[0])
    p.add_argument("--ledger", help="ledger file (default: $META_HARNESS_LEDGER or ./.meta-harness/lanes.json)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create the ledger for a repository")
    s.add_argument("--repo", required=True)
    s.add_argument("--base", default="HEAD", help="commit every lane starts from (default HEAD)")
    s.add_argument("--protected", action="append", default=[], help="path glob only the main thread may change (repeatable)")
    s.add_argument("--forbid-message", action="append", default=[], help="regex a lane commit message must not match (repeatable)")
    s.add_argument("--worktree-root", help="directory for lane worktrees (default <repo>.lanes next to the repo)")
    s.add_argument("--max-claude", type=int, default=3)
    s.add_argument("--max-codex", type=int, default=2)

    s = sub.add_parser("add", help="plan a lane")
    s.add_argument("lane")
    s.add_argument("--engine", required=True, choices=ENGINES)
    s.add_argument("--own", action="append", default=[], help="path glob the lane may write (repeatable)")
    s.add_argument("--claim", action="append", default=[], help="shared resource the lane uses, e.g. migration:0015 or port:5433 (repeatable)")
    s.add_argument("--proof", help="command that proves the lane")
    s.add_argument("--issue", help="tracker reference")
    s.add_argument("--note")

    sub.add_parser("check", help="fail when live lanes overlap or share a claim")

    s = sub.add_parser("start", help="create the lane worktree and branch from the ledger base")
    s.add_argument("lane")

    s = sub.add_parser("audit", help="check a lane's diff against its owned paths and message rules")
    s.add_argument("lane")

    s = sub.add_parser("set", help="change a lane's state or metadata")
    s.add_argument("lane")
    s.add_argument("--state", choices=STATES)
    s.add_argument("--note")
    s.add_argument("--pid", type=int)
    s.add_argument("--agent")
    s.add_argument("--worktree")
    s.add_argument("--branch")
    s.add_argument(
        "--evidence", action="append", default=[],
        help="one proof line for the close: the command, its exit code, the selected test count and the SHA "
        "(repeat the flag; `integrated` needs at least one)",
    )
    s.add_argument(
        "--allow-unapplied", metavar="REASON",
        help="integrate although `git cherry` finds commits not applied to the repository HEAD "
        "(a conflict you resolved by hand changes the patch id); the reason is recorded",
    )

    s = sub.add_parser("run-codex", help="run a Codex lane in the foreground with a forced sandbox")
    s.add_argument("lane")
    s.add_argument("--brief", required=True)
    s.add_argument("--model", help="Codex model (default: $META_HARNESS_CODEX_MODEL, else Codex's own default)")
    s.add_argument("--effort", help="reasoning effort (default: $META_HARNESS_CODEX_EFFORT, else Codex's own default)")
    s.add_argument("--lang", default="English")
    s.add_argument("--timeout", type=int, default=5400, help="seconds before the run is killed (default 5400)")
    s.add_argument("--add-dir", action="append", default=[], help="extra writable directory, e.g. a package cache (repeatable)")
    s.add_argument("--codex-bin")

    s = sub.add_parser("clean", help="remove a finished lane's worktree and branch")
    s.add_argument("lane")
    s.add_argument("--force", action="store_true")

    s = sub.add_parser("status", help="show the ledger")
    s.add_argument("--json", action="store_true")
    return p


COMMANDS = {
    "init": cmd_init, "add": cmd_add, "check": cmd_check, "start": cmd_start, "audit": cmd_audit,
    "set": cmd_set, "run-codex": cmd_run_codex, "clean": cmd_clean, "status": cmd_status,
}


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.cmd](args, ledger_path(args.ledger))
    except LaneError as exc:
        print(f"lanes: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
