"""Tests for skills/meta-harness/scripts/lanes.py (stdlib only, run with unittest)."""

from __future__ import annotations

import contextlib
import fcntl
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "meta-harness" / "scripts" / "lanes.py"
spec = importlib.util.spec_from_file_location("lanes", SCRIPT)
lanes = importlib.util.module_from_spec(spec)
sys.modules["lanes"] = lanes
spec.loader.exec_module(lanes)

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test Author",
    "GIT_AUTHOR_EMAIL": "author@example.invalid",
    "GIT_COMMITTER_NAME": "Test Author",
    "GIT_COMMITTER_EMAIL": "author@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}


def git(cwd, *args, check=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_ENV)
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {args} failed: {proc.stderr}")
    return proc.stdout.strip()


def write(path: Path, text: str = "x\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def run_cli(*argv):
    """Run lanes.main in-process, return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = lanes.main(list(argv))
        except SystemExit as exc:  # argparse errors
            code = exc.code if isinstance(exc.code, int) else 2
    return code, out.getvalue(), err.getvalue()


class GlobTests(unittest.TestCase):
    def test_path_matches(self):
        cases = [
            ("apps/ops/src/a.ts", "apps/ops/**", True),
            ("apps/ops", "apps/ops/**", True),  # ** matches zero components
            ("apps/opsx/a.ts", "apps/ops/**", False),
            ("apps/ops/a.ts", "apps/ops/", True),  # trailing slash means everything below
            ("pnpm-lock.yaml", "pnpm-lock.yaml", True),
            ("sub/pnpm-lock.yaml", "pnpm-lock.yaml", False),
            ("a/b/c.ts", "a/*/c.ts", True),
            ("a/b/d/c.ts", "a/*/c.ts", False),  # * never crosses a slash
            ("a/b/d/c.ts", "a/**/c.ts", True),
            ("a/c.ts", "a/**/c.ts", True),
            ("packages/x/test/a.test.ts", "packages/*/test/**", True),
            ("a.py", "*.py", True),
            ("dir/a.py", "*.py", False),
            ("dir/a.py", "**/*.py", True),
            (".hidden/x", "**", True),
        ]
        for path, glob, want in cases:
            with self.subTest(path=path, glob=glob):
                self.assertEqual(lanes.path_matches(path, glob), want)

    def test_glob_overlap(self):
        cases = [
            ("apps/ops/**", "apps/reconciler/**", False),
            ("apps/ops/**", "apps/ops/src/a.ts", True),
            ("apps/ops/**", "apps/**", True),
            ("packages/ledger/src/invoicing.ts", "packages/ledger/**", True),
            ("packages/ledger/src/a.ts", "packages/ledger/test/a.ts", False),
            ("*.ts", "*.py", False),
            ("*.ts", "a*", True),
            ("apps/*/src/x.ts", "apps/ops/**", True),
            ("apps/*/src/x.ts", "packages/**", False),
            ("a/**/z", "a/b/c/z", True),
            ("a/**/z", "a/b/c/y", False),
            ("docs/", "docs/a.md", True),
            ("migrations/0015_*.sql", "migrations/0016_*.sql", False),
            ("migrations/0015_*.sql", "migrations/*.sql", True),
            ("**", "anything/at/all", True),
        ]
        for a, b, want in cases:
            with self.subTest(a=a, b=b):
                self.assertEqual(lanes.glob_overlap(a, b), want)
                self.assertEqual(lanes.glob_overlap(b, a), want)  # symmetric


class RepoCase(unittest.TestCase):
    """Base class: a throwaway git repo plus a ledger beside it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mh-test-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        write(self.repo / "README.md", "hello\n")
        write(self.repo / "apps/ops/src/index.ts", "// ops\n")
        write(self.repo / "apps/reconciler/src/index.ts", "// rec\n")
        write(self.repo / "pnpm-lock.yaml", "lock\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.ledger = root / "ledger" / "lanes.json"
        self.root = root
        self._env = dict(os.environ)
        os.environ.update(GIT_ENV)
        for key in [k for k in os.environ if k.startswith("GIT_") and k not in GIT_ENV]:
            del os.environ[key]
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        os.environ.clear()
        os.environ.update(self._env)

    def cli(self, *argv):
        return run_cli("--ledger", str(self.ledger), *argv)

    def init(self, *extra):
        code, out, err = self.cli(
            "init", "--repo", str(self.repo), "--base", "HEAD",
            "--protected", "pnpm-lock.yaml", "--protected", "docs/generated/**",
            "--forbid-message", "Co-Authored-By", "--forbid-message", "Generated with",
            "--worktree-root", str(self.root / "wt"),
            *extra,
        )
        self.assertEqual(code, 0, err)

    def add(self, lane, engine, own, claims=(), expect=0):
        argv = ["add", lane, "--engine", engine]
        for g in own:
            argv += ["--own", g]
        for c in claims:
            argv += ["--claim", c]
        code, out, err = self.cli(*argv)
        self.assertEqual(code, expect, err or out)
        return code, out, err

    def data(self):
        return json.loads(self.ledger.read_text())


class InitAddTests(RepoCase):
    def test_init_records_repo_and_resolved_base(self):
        self.init()
        data = self.data()
        self.assertEqual(data["base"], self.base)
        self.assertEqual(data["repo"], str(self.repo))
        self.assertEqual(data["caps"], {"claude": 3, "codex": 2})
        self.assertEqual(data["lanes"], {})

    def test_init_refuses_to_overwrite(self):
        self.init()
        code, _, err = self.cli("init", "--repo", str(self.repo), "--base", "HEAD")
        self.assertNotEqual(code, 0)
        self.assertIn("exists", err)

    def test_init_refuses_non_repo(self):
        code, _, err = self.cli("init", "--repo", str(self.root), "--base", "HEAD")
        self.assertNotEqual(code, 0)

    def test_add_validates_input(self):
        self.init()
        self.add("a", "claude", ["apps/ops/**"])
        self.add("a", "claude", ["apps/x/**"], expect=1)  # duplicate id
        self.add("Bad Id", "claude", ["apps/y/**"], expect=1)  # bad id
        self.add("b", "gemini", ["apps/y/**"], expect=2)  # argparse: unknown engine
        self.add("c", "claude", [], expect=1)  # a worker lane owns something
        self.add("d", "claude", ["/etc/**"], expect=1)  # absolute path
        self.add("e", "claude", ["../outside/**"], expect=1)  # escapes the repo

    def test_add_refuses_protected_paths(self):
        self.init()
        self.add("a", "claude", ["pnpm-lock.yaml"], expect=1)
        self.add("b", "claude", ["docs/**"], expect=1)  # overlaps docs/generated/**
        self.add("m", "main", ["pnpm-lock.yaml"], expect=0)  # the main thread may own protected paths


class CheckTests(RepoCase):
    def test_disjoint_lanes_pass(self):
        self.init()
        self.add("a", "claude", ["apps/ops/**"], ["port:5433"])
        self.add("b", "codex", ["apps/reconciler/**"], ["port:5434"])
        code, out, err = self.cli("check")
        self.assertEqual(code, 0, err)
        self.assertIn("2 lanes", out)

    def test_overlapping_paths_fail(self):
        self.init()
        self.add("a", "claude", ["apps/**"])
        self.add("b", "codex", ["apps/ops/src/index.ts"])
        code, out, err = self.cli("check")
        self.assertEqual(code, 1)
        self.assertIn("a", err)
        self.assertIn("b", err)
        self.assertIn("overlap", err)

    def test_shared_claim_fails(self):
        self.init()
        self.add("a", "claude", ["apps/ops/**"], ["migration:0015"])
        self.add("b", "codex", ["apps/reconciler/**"], ["migration:0015"])
        code, _, err = self.cli("check")
        self.assertEqual(code, 1)
        self.assertIn("migration:0015", err)

    def test_dropped_lane_is_ignored(self):
        self.init()
        self.add("a", "claude", ["apps/**"])
        self.add("b", "codex", ["apps/ops/**"])
        self.assertEqual(self.cli("set", "b", "--state", "dropped")[0], 0)
        self.assertEqual(self.cli("check")[0], 0)

    def test_empty_ledger_is_not_a_pass(self):
        self.init()
        code, _, err = self.cli("check")
        self.assertEqual(code, 1)
        self.assertIn("no lanes", err)


class StartCleanTests(RepoCase):
    def test_start_creates_worktree_on_base(self):
        self.init()
        self.add("a", "claude", ["apps/ops/**"])
        code, out, err = self.cli("start", "a")
        self.assertEqual(code, 0, err)
        wt = Path(self.data()["lanes"]["a"]["worktree"])
        self.assertTrue((wt / "README.md").exists())
        self.assertEqual(git(wt, "rev-parse", "HEAD"), self.base)
        self.assertEqual(git(wt, "rev-parse", "--abbrev-ref", "HEAD"), "lane/a")
        self.assertEqual(self.cli("start", "a")[0], 1)  # second start refuses

    def test_start_refuses_a_lane_whose_paths_overlap_a_live_lane(self):
        self.init()
        self.add("a", "claude", ["apps/ops/**"])
        self.add("b", "claude", ["apps/ops/src/**"])
        code, _, err = self.cli("start", "a")
        self.assertEqual(code, 1)
        self.assertIn("overlap", err)
        self.assertIsNone(self.data()["lanes"]["a"]["worktree"])

    def test_start_warns_when_the_worktree_is_under_a_temp_dir(self):
        self.init()  # the test worktree root lives under the system temp dir
        self.add("a", "codex", ["apps/ops/**"])
        code, out, err = self.cli("start", "a")
        self.assertEqual(code, 0)
        self.assertIn("temp directory", err)

    def test_start_refuses_a_lane_that_already_has_a_harness_worktree(self):
        self.init()
        self.add("a", "claude", ["apps/ops/**"])
        other = self.root / "elsewhere"
        other.mkdir()
        self.cli("set", "a", "--state", "running", "--worktree", str(other), "--branch", "agent-1")
        code, _, err = self.cli("start", "a")
        self.assertEqual(code, 1)
        self.assertIn("already", err)
        self.assertEqual(len(git(self.repo, "worktree", "list").splitlines()), 1)

    def test_start_pins_base_even_when_main_moves(self):
        self.init()
        self.add("a", "claude", ["apps/ops/**"])
        write(self.repo / "later.txt")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "later")
        self.assertEqual(self.cli("start", "a")[0], 0)
        wt = Path(self.data()["lanes"]["a"]["worktree"])
        self.assertEqual(git(wt, "rev-parse", "HEAD"), self.base)
        self.assertFalse((wt / "later.txt").exists())

    def test_clean_removes_worktree_and_branch(self):
        self.init()
        self.add("a", "claude", ["apps/ops/**"])
        self.cli("start", "a")
        wt = Path(self.data()["lanes"]["a"]["worktree"])
        self.assertEqual(self.cli("clean", "a")[0], 1)  # state planned/running: refuse
        self.cli("set", "a", "--state", "dropped")
        code, _, err = self.cli("clean", "a")
        self.assertEqual(code, 0, err)
        self.assertFalse(wt.exists())
        self.assertNotIn("lane/a", git(self.repo, "branch", "--list"))
        self.assertEqual(len(git(self.repo, "worktree", "list").splitlines()), 1)


class AuditTests(RepoCase):
    def started(self, own=("apps/ops/**",), engine="claude"):
        self.init()
        self.add("a", engine, list(own))
        self.assertEqual(self.cli("start", "a")[0], 0)
        return Path(self.data()["lanes"]["a"]["worktree"])

    def test_clean_changes_inside_owned_paths_pass(self):
        wt = self.started()
        write(wt / "apps/ops/src/new.ts")
        write(wt / "apps/ops/src/index.ts", "// changed\n")
        code, out, err = self.cli("audit", "a")
        self.assertEqual(code, 0, err)
        self.assertIn("apps/ops/src/new.ts", out)
        self.assertTrue(self.data()["lanes"]["a"]["audit"]["ok"])

    def test_untracked_file_outside_owned_paths_fails(self):
        wt = self.started()
        write(wt / "apps/reconciler/src/stray.ts")
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("apps/reconciler/src/stray.ts", err)
        self.assertFalse(self.data()["lanes"]["a"]["audit"]["ok"])

    def test_modified_tracked_file_outside_owned_paths_fails(self):
        wt = self.started()
        write(wt / "README.md", "edited\n")
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("README.md", err)

    def test_deleted_file_outside_owned_paths_fails(self):
        wt = self.started()
        (wt / "README.md").unlink()
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("README.md", err)

    def test_committed_change_is_audited_too(self):
        wt = self.started()
        write(wt / "README.md", "edited\n")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", "work")
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("README.md", err)

    def test_protected_path_is_named_as_protected(self):
        wt = self.started()
        write(wt / "pnpm-lock.yaml", "changed\n")
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("protected", err)

    def test_worker_lane_cannot_own_everything(self):
        self.init()
        self.add("a", "claude", ["**"], expect=1)  # ** overlaps the protected list

    def test_main_lane_may_change_protected_paths_it_owns(self):
        self.init()
        self.add("m", "main", ["pnpm-lock.yaml"])
        self.assertEqual(self.cli("start", "m")[0], 0)
        wt = Path(self.data()["lanes"]["m"]["worktree"])
        write(wt / "pnpm-lock.yaml", "regenerated\n")
        self.assertEqual(self.cli("audit", "m")[0], 0)

    def test_forbidden_commit_message_fails(self):
        wt = self.started()
        write(wt / "apps/ops/src/new.ts")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", "feat\n\nCo-Authored-By: Someone <x@example.invalid>")
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("Co-Authored-By", err)

    def test_empty_diff_is_not_a_pass(self):
        self.started()
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("no changes", err)

    def test_stale_base_is_reported_but_diff_uses_merge_base(self):
        self.init()
        self.add("a", "claude", ["apps/ops/**"])
        # a lane branch that started one commit before the ledger base
        write(self.repo / "later.txt")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "later")
        wt = self.root / "wt" / "stale"
        git(self.repo, "worktree", "add", "-q", "-b", "lane/a", str(wt), "HEAD~1")
        self.cli("set", "a", "--state", "running", "--worktree", str(wt), "--branch", "lane/a")
        # base in the ledger is still the first commit, so move it forward to simulate a later session
        data = self.data()
        data["base"] = git(self.repo, "rev-parse", "HEAD")
        self.ledger.write_text(json.dumps(data))
        write(wt / "apps/ops/src/new.ts")
        code, out, err = self.cli("audit", "a")
        self.assertEqual(code, 0, err)
        self.assertIn("stale", out)

    def test_stray_commit_reverted_in_the_working_tree_is_still_caught(self):
        wt = self.started()
        original = (wt / "README.md").read_text()
        write(wt / "README.md", "stray\n")
        write(wt / "apps/ops/src/ok.ts")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", "work")
        (wt / "README.md").write_text(original)  # the working tree looks clean; the commit is not
        # against the base the tree looks clean for README.md: only the new in-scope file differs
        self.assertEqual(git(wt, "diff", "--name-only", self.base).strip(), "apps/ops/src/ok.ts")
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("README.md", err)

    def test_stray_commit_undone_by_a_later_commit_is_still_caught(self):
        wt = self.started()
        write(wt / "apps/ops/src/ok.ts")
        write(wt / "stray.txt")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", "work")
        git(wt, "rm", "-q", "stray.txt")
        git(wt, "commit", "-q", "-m", "undo")
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("stray.txt", err)

    def test_stray_file_added_and_removed_by_merge_commits_is_still_caught(self):
        wt = self.started()
        git(wt, "branch", "side")
        git(wt, "branch", "side2")
        git(wt, "checkout", "-q", "side")
        write(wt / "apps/ops/src/a.ts")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", "side work")
        git(wt, "checkout", "-q", "side2")
        write(wt / "apps/ops/src/c.ts")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", "side2 work")
        git(wt, "checkout", "-q", "-B", "lane-work", self.base)
        write(wt / "apps/ops/src/b.ts")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", "lane work")
        git(wt, "merge", "-q", "--no-ff", "--no-commit", "side")
        write(wt / "stray.txt")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", "merge one")
        git(wt, "merge", "-q", "--no-ff", "--no-commit", "side2")
        git(wt, "rm", "-q", "stray.txt")
        git(wt, "commit", "-q", "-m", "merge two")
        names = git(wt, "diff", "--name-only", self.base).split()
        self.assertNotIn("stray.txt", names)  # the net diff is clean; only the merge commits know
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("stray.txt", err)

    def test_dirty_submodule_never_runs_the_submodule_config(self):
        wt = self.started()
        sub = wt / "apps/ops/vendor/sub"
        sub.mkdir(parents=True)
        git(sub, "init", "-q", "-b", "main")
        write(sub / "f.txt", "one\n")
        git(sub, "add", "-A")
        git(sub, "commit", "-q", "-m", "sub")
        git(wt, "add", "apps/ops/vendor/sub")
        marker = self.root / "pwned-sub"
        with (sub / ".git" / "config").open("a") as fh:
            fh.write(f'[filter "x"]\n\tclean = touch {marker}; cat\n')
        write(sub / ".gitattributes", "f.txt filter=x\n")
        write(sub / "f.txt", "two\n")  # same size, new mtime: git hashes it through the clean filter
        code, _, err = self.cli("audit", "a")
        self.assertFalse(marker.exists(), "the submodule's own config ran during the audit")
        self.assertEqual(code, 0, err)

    def test_a_dirty_submodule_never_runs_its_config_when_the_lane_is_integrated(self):
        wt = self.started()
        sub = wt / "apps/ops/vendor/sub"
        sub.mkdir(parents=True)
        git(sub, "init", "-q", "-b", "main")
        write(sub / "f.txt", "one\n")
        git(sub, "add", "-A")
        git(sub, "commit", "-q", "-m", "sub")
        git(wt, "add", "apps/ops/vendor/sub")
        git(wt, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "work")
        self.cli("set", "a", "--state", "running")
        self.cli("set", "a", "--state", "reported")
        marker = self.root / "pwned-sub-integrate"
        with (sub / ".git" / "config").open("a") as fh:
            fh.write(f'[filter "x"]\n\tclean = touch {marker}; cat\n')
        write(sub / ".gitattributes", "f.txt filter=x\n")
        write(sub / "f.txt", "two\n")
        self.assertEqual(self.cli("audit", "a")[0], 0)
        code, _, err = self.cli("set", "a", "--state", "integrated", "--allow-unapplied", "test", "--evidence", "x: rc=0")
        self.assertFalse(marker.exists(), "the submodule's own config ran while the lane was integrated")
        self.assertEqual(code, 0, err)

    def test_audit_refuses_a_lane_whose_recorded_process_is_alive(self):
        wt = self.started()
        write(wt / "apps/ops/src/ok.ts")
        self.assertEqual(self.cli("set", "a", "--pid", str(os.getpid()))[0], 0)
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("still running", err)

    def test_a_zero_or_negative_pid_is_never_a_live_lane(self):
        # kill(0, 0) and kill(-1, 0) address whole process groups and always succeed
        wt = self.started()
        write(wt / "apps/ops/src/ok.ts")
        for pid in ("0", "-1"):
            self.assertEqual(self.cli("set", "a", f"--pid={pid}")[0], 0)
            code, _, err = self.cli("audit", "a")
            self.assertEqual(code, 0, f"pid {pid}: {err}")

    def test_audit_accepts_a_lane_whose_recorded_process_has_exited(self):
        wt = self.started()
        write(wt / "apps/ops/src/ok.ts")
        done = subprocess.Popen(["true"])
        done.wait()
        self.assertEqual(self.cli("set", "a", "--pid", str(done.pid))[0], 0)
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 0, err)

    def test_replaced_git_link_with_hostile_config_is_refused_and_never_executed(self):
        wt = self.started()
        write(wt / "apps/ops/src/ok.ts")
        marker = self.root / "pwned"
        hook = self.root / "hook.sh"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
        (wt / ".git").unlink()
        git_dir = wt / ".git"
        git_dir.mkdir()
        (git_dir / "HEAD").write_text("ref: refs/heads/main\n")
        (git_dir / "config").write_text(
            f"[core]\n\trepositoryformatversion = 0\n\tfsmonitor = {hook}\n"
        )
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("not a plain file", err)
        self.assertFalse(marker.exists())

    def test_symlinked_git_link_is_refused(self):
        wt = self.started()
        write(wt / "apps/ops/src/ok.ts")
        target = self.root / "elsewhere.git"
        target.write_text((wt / ".git").read_text())
        (wt / ".git").unlink()
        (wt / ".git").symlink_to(target)
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("not a plain file", err)

    def test_git_link_pointing_at_another_admin_dir_is_refused(self):
        wt = self.started()
        write(wt / "apps/ops/src/ok.ts")
        other = self.root / "other-repo"
        other.mkdir()
        git(other, "init", "-q", "-b", "main")
        (wt / ".git").write_text(f"gitdir: {other / '.git'}\n")
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)

    def test_a_tree_that_changes_during_the_audit_fails_it(self):
        wt = self.started()
        write(wt / "apps/ops/src/ok.ts")
        real = lanes.fingerprint
        calls = []

        def racing(*args, **kwargs):
            calls.append(1)
            result = real(*args, **kwargs)
            if len(calls) == 1:
                write(wt / "apps/ops/src/late.ts")  # the lane writes while the audit runs
            return result

        lanes.fingerprint = racing
        try:
            code, _, err = self.cli("audit", "a")
        finally:
            lanes.fingerprint = real
        self.assertEqual(code, 1)
        self.assertIn("changed while", err)
        self.assertFalse(self.data()["lanes"]["a"]["audit"]["ok"])

    def test_a_change_staged_and_then_restored_on_disk_is_caught(self):
        wt = self.started()
        write(wt / "apps/ops/src/ok.ts")
        write(wt / "README.md", "edited\n")
        git(wt, "add", "README.md")
        write(wt / "README.md", "hello\n")  # the disk matches HEAD again, the index does not
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("README.md", err)

    def test_a_file_staged_and_then_deleted_from_disk_is_caught(self):
        wt = self.started()
        write(wt / "apps/ops/src/ok.ts")
        write(wt / "apps/reconciler/src/stray.ts")
        git(wt, "add", "apps/reconciler/src/stray.ts")
        (wt / "apps/reconciler/src/stray.ts").unlink()
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("stray.ts", err)

    def test_staging_after_the_audit_changes_the_fingerprint(self):
        wt = self.started()
        write(wt / "apps/ops/src/ok.ts")
        self.assertEqual(self.cli("audit", "a")[0], 0)
        before = self.data()["lanes"]["a"]["audit"]["fingerprint"]
        write(wt / "README.md", "edited\n")
        git(wt, "add", "README.md")
        write(wt / "README.md", "hello\n")
        repo = Path(self.data()["repo"])
        mb = lanes._merge_base(repo, wt, self.data()["base"])
        self.assertNotEqual(lanes.fingerprint(repo, wt, mb), before)

    def test_assume_unchanged_and_skip_worktree_flags_are_refused(self):
        for flag in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag=flag):
                wt = self.started()
                write(wt / "apps/ops/src/ok.ts")
                git(wt, "update-index", flag, "apps/reconciler/src/index.ts")
                write(wt / "apps/reconciler/src/index.ts", "// hidden edit\n")
                code, _, err = self.cli("audit", "a")
                self.assertEqual(code, 1)
                self.assertIn("apps/reconciler/src/index.ts", err)
                self.assertIn("hides", err)
                shutil.rmtree(self.root / "wt", ignore_errors=True)
                git(self.repo, "worktree", "prune")
                git(self.repo, "branch", "-D", "lane/a")
                self.ledger.unlink()

    def test_a_clean_filter_from_the_user_config_is_never_run(self):
        wt = self.started()
        marker = self.root / "filter-ran"
        script = self.root / "filter.sh"
        script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
        script.chmod(0o755)
        config = self.root / "evil.gitconfig"
        config.write_text(f'[filter "evil"]\n\tclean = {script}\n')
        write(wt / ".gitattributes", "* filter=evil\n")
        write(wt / "apps/ops/src/index.ts", "// changed\n")
        # control: git itself runs the filter when it reads the lane with this config
        os.environ["GIT_CONFIG_GLOBAL"] = str(config)
        subprocess.run(["git", "-C", str(wt), "diff", "--name-only", "HEAD"], capture_output=True, env=dict(os.environ))
        self.assertTrue(marker.exists(), "the control did not trigger the filter, so this test proves nothing")
        marker.unlink()
        self.cli("audit", "a")
        self.assertFalse(marker.exists(), "audit ran a clean filter that only the user config defines")

    def test_setting_a_hiding_flag_after_the_audit_invalidates_it(self):
        wt = self.started()
        write(wt / "apps/ops/src/new.ts")
        git(wt, "add", "-A")
        git(wt, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "work")
        self.assertEqual(self.cli("audit", "a")[0], 0)
        git(wt, "update-index", "--assume-unchanged", "apps/ops/src/new.ts")
        git(self.repo, "cherry-pick", git(wt, "rev-parse", "HEAD"))
        self.cli("set", "a", "--state", "running")
        self.cli("set", "a", "--state", "reported")
        code, _, err = self.cli("set", "a", "--state", "integrated", "--evidence", "x: rc=0")
        self.assertEqual(code, 1)
        self.assertIn("changed since", err)

    def test_audit_without_worktree_fails(self):
        self.init()
        self.add("a", "claude", ["apps/ops/**"])
        code, _, err = self.cli("audit", "a")
        self.assertEqual(code, 1)
        self.assertIn("worktree", err)


class SetTests(RepoCase):
    def test_transition_rules(self):
        self.init()
        self.add("a", "claude", ["apps/ops/**"])
        self.assertEqual(self.cli("set", "a", "--state", "reported")[0], 1)  # planned -> reported
        self.assertEqual(self.cli("set", "a", "--state", "running")[0], 0)
        self.assertEqual(self.cli("set", "a", "--state", "planned")[0], 1)  # no going back
        self.assertEqual(self.cli("set", "a", "--state", "failed", "--note", "boom")[0], 0)
        self.assertEqual(self.cli("set", "a", "--state", "running")[0], 0)  # a failed lane can retry
        self.assertEqual(self.data()["lanes"]["a"]["note"], "boom")

    def test_unknown_lane_fails(self):
        self.init()
        self.assertEqual(self.cli("set", "nope", "--state", "running")[0], 1)

    def test_engine_cap_blocks_extra_running_lane(self):
        self.init("--max-codex", "1")
        self.add("a", "codex", ["apps/ops/**"])
        self.add("b", "codex", ["apps/reconciler/**"])
        self.assertEqual(self.cli("set", "a", "--state", "running")[0], 0)
        code, _, err = self.cli("set", "b", "--state", "running")
        self.assertEqual(code, 1)
        self.assertIn("cap", err)
        self.cli("set", "a", "--state", "reported")
        self.assertEqual(self.cli("set", "b", "--state", "running")[0], 0)

    EVIDENCE = ("--evidence", "pytest: rc=0, 3 passed, sha abc")

    def lane_in_review(self, files=("apps/ops/src/new.ts",)):
        self.init()
        self.add("a", "claude", ["apps/ops/**"])
        self.cli("start", "a")
        wt = Path(self.data()["lanes"]["a"]["worktree"])
        self.cli("set", "a", "--state", "running")
        self.cli("set", "a", "--state", "reported")
        for f in files:
            write(wt / f)
        return wt

    def commit_lane(self, wt, message="lane work"):
        git(wt, "add", "-A")
        git(wt, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", message)
        return git(wt, "rev-parse", "HEAD")

    def test_integrated_requires_a_passing_audit_of_the_current_tree(self):
        wt = self.lane_in_review()
        self.commit_lane(wt)
        code, _, err = self.cli("set", "a", "--state", "integrated", *self.EVIDENCE)
        self.assertEqual(code, 1)  # never audited
        self.assertIn("audit", err)
        self.assertEqual(self.cli("audit", "a")[0], 0)
        # the lane changes after the audit: the audit no longer covers the tree
        write(wt / "apps/ops/src/newer.ts")
        code, _, err = self.cli("set", "a", "--state", "integrated", *self.EVIDENCE)
        self.assertEqual(code, 1)
        self.assertIn("changed since", err)

    def test_failed_audit_blocks_integration(self):
        wt = self.lane_in_review()
        write(wt / "README.md", "edited\n")
        self.assertEqual(self.cli("audit", "a")[0], 1)
        self.assertEqual(self.cli("set", "a", "--state", "integrated", *self.EVIDENCE)[0], 1)

    def test_integrated_refuses_a_lane_with_uncommitted_work(self):
        wt = self.lane_in_review()
        self.assertEqual(self.cli("audit", "a")[0], 0)
        code, _, err = self.cli("set", "a", "--state", "integrated", *self.EVIDENCE)
        self.assertEqual(code, 1)
        self.assertIn("uncommitted", err)
        self.assertEqual(self.data()["lanes"]["a"]["state"], "reported")

    def test_integrated_refuses_commits_that_the_repository_does_not_hold(self):
        wt = self.lane_in_review()
        self.commit_lane(wt)
        self.assertEqual(self.cli("audit", "a")[0], 0)
        code, _, err = self.cli("set", "a", "--state", "integrated", *self.EVIDENCE)
        self.assertEqual(code, 1)
        self.assertIn("not applied", err)
        self.assertEqual(self.data()["lanes"]["a"]["state"], "reported")

    def test_integrated_is_accepted_once_the_commits_are_in_the_repository(self):
        wt = self.lane_in_review()
        sha = self.commit_lane(wt)
        self.assertEqual(self.cli("audit", "a")[0], 0)
        git(self.repo, "cherry-pick", sha)
        code, _, err = self.cli("set", "a", "--state", "integrated", *self.EVIDENCE)
        self.assertEqual(code, 0, err)
        lane = self.data()["lanes"]["a"]
        self.assertEqual(lane["state"], "integrated")
        self.assertEqual(lane["evidence"], ["pytest: rc=0, 3 passed, sha abc"])
        self.assertNotIn("unapplied_ok", lane)

    def test_integrated_with_an_override_records_the_reason(self):
        wt = self.lane_in_review()
        self.commit_lane(wt)
        self.assertEqual(self.cli("audit", "a")[0], 0)
        code, _, err = self.cli("set", "a", "--state", "integrated", "--allow-unapplied", "resolved by hand", *self.EVIDENCE)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.data()["lanes"]["a"]["unapplied_ok"], "resolved by hand")

    def test_integrated_needs_evidence(self):
        wt = self.lane_in_review()
        sha = self.commit_lane(wt)
        self.assertEqual(self.cli("audit", "a")[0], 0)
        git(self.repo, "cherry-pick", sha)
        code, _, err = self.cli("set", "a", "--state", "integrated")
        self.assertEqual(code, 1)
        self.assertIn("evidence", err)
        self.assertEqual(self.data()["lanes"]["a"]["state"], "reported")

    def test_main_lane_needs_no_audit_but_still_needs_evidence(self):
        self.init()
        self.add("m", "main", ["docs/**"])
        self.cli("set", "m", "--state", "running")
        self.cli("set", "m", "--state", "reported")
        self.assertEqual(self.cli("set", "m", "--state", "integrated")[0], 1)
        self.assertEqual(self.cli("set", "m", "--state", "integrated", *self.EVIDENCE)[0], 0)


FAKE_CODEX = textwrap.dedent(
    """\
    #!/usr/bin/env python3
    import json, os, pathlib, sys
    argv = sys.argv[1:]
    prompt = sys.stdin.read()
    out = None
    for i, a in enumerate(argv):
        if a == "-o":
            out = argv[i + 1]
    pathlib.Path(os.environ["FAKE_CODEX_RECORD"]).write_text(
        json.dumps({"argv": argv, "cwd": os.getcwd(), "prompt": prompt, "tmpdir": os.environ.get("TMPDIR")})
    )
    mode = os.environ.get("FAKE_CODEX_MODE", "ok")
    if mode == "ok":
        pathlib.Path("apps/ops/src/made.ts").write_text("// made\\n")
        pathlib.Path(out).write_text("Decisions: none\\nDone.\\n")
        sys.exit(0)
    if mode == "credits":
        print("Your workspace is out of credits", file=sys.stderr)
        pathlib.Path(out).write_text("")
        sys.exit(1)
    if mode == "rcfail":
        pathlib.Path(out).write_text("I finished, honest.\\n")
        print("boom", file=sys.stderr)
        sys.exit(3)
    if mode == "empty":
        pathlib.Path(out).write_text("")
        sys.exit(0)
    if mode == "hang":
        import time
        time.sleep(60)
    """
)


class RunCodexTests(RepoCase):
    def setUp(self):
        super().setUp()
        self.record = self.root / "record.json"
        self.bin = self.root / "bin" / "codex"
        self.bin.parent.mkdir()
        self.bin.write_text(FAKE_CODEX)
        self.bin.chmod(self.bin.stat().st_mode | stat.S_IEXEC)
        os.environ["FAKE_CODEX_RECORD"] = str(self.record)
        self.brief = self.root / "brief.md"
        self.brief.write_text("# Brief\nBuild the thing.\n")
        self.init()
        self.add("a", "codex", ["apps/ops/**"])
        self.assertEqual(self.cli("start", "a")[0], 0)
        self.wt = Path(self.data()["lanes"]["a"]["worktree"])

    def run_lane(self, mode="ok", *extra):
        os.environ["FAKE_CODEX_MODE"] = mode
        return self.cli("run-codex", "a", "--brief", str(self.brief), "--codex-bin", str(self.bin), *extra)

    def test_model_and_effort_flags_are_omitted_when_unset(self):
        os.environ.pop("META_HARNESS_CODEX_MODEL", None)
        os.environ.pop("META_HARNESS_CODEX_EFFORT", None)
        self.assertEqual(self.run_lane()[0], 0)
        argv = json.loads(self.record.read_text())["argv"]
        self.assertNotIn("-m", argv)
        self.assertNotIn("-c", argv)

    def test_model_and_effort_come_from_the_environment(self):
        os.environ["META_HARNESS_CODEX_MODEL"] = "env-model"
        os.environ["META_HARNESS_CODEX_EFFORT"] = "low"
        self.assertEqual(self.run_lane()[0], 0)
        argv = json.loads(self.record.read_text())["argv"]
        self.assertEqual(argv[argv.index("-m") + 1], "env-model")
        self.assertIn("model_reasoning_effort=low", argv)

    def test_success_forces_sandbox_and_marks_reported(self):
        code, out, err = self.run_lane("ok", "--model", "gpt-6.1-terra", "--effort", "medium")
        self.assertEqual(code, 0, err)
        rec = json.loads(self.record.read_text())
        argv = rec["argv"]
        self.assertEqual(argv[0], "exec")
        self.assertEqual(argv[argv.index("--sandbox") + 1], "workspace-write")
        self.assertEqual(argv[argv.index("-C") + 1], str(self.wt))
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.1-terra")
        self.assertIn("model_reasoning_effort=medium", argv)
        self.assertNotIn("danger-full-access", " ".join(argv))
        self.assertEqual(argv[-1], "-")  # prompt arrives on stdin
        self.assertEqual(rec["cwd"], str(self.wt))
        self.assertIn("Build the thing.", rec["prompt"])
        self.assertIn("never stop to ask", rec["prompt"].lower())
        self.assertIn("English", rec["prompt"])
        self.assertIn("apps/ops/**", rec["prompt"])
        self.assertIn("pnpm-lock.yaml", rec["prompt"])  # protected paths are named in the prompt
        lane = self.data()["lanes"]["a"]
        self.assertEqual(lane["state"], "reported")
        run_dir = Path(lane["run_dir"])
        self.assertIn("Done.", (run_dir / "last.txt").read_text())
        self.assertEqual((run_dir / "rc").read_text().strip(), "0")
        self.assertTrue((self.wt / "apps/ops/src/made.ts").exists())

    def test_scratch_dir_is_added_and_outside_the_worktree(self):
        self.run_lane()
        argv = json.loads(self.record.read_text())["argv"]
        added = [argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir"]
        self.assertEqual(len(added), 1)
        self.assertFalse(added[0].startswith(str(self.wt)))
        self.assertTrue(Path(added[0]).is_dir())

    def test_tmpdir_points_at_the_lane_scratch_dir(self):
        self.run_lane()
        rec = json.loads(self.record.read_text())
        scratch = Path(self.data()["lanes"]["a"]["run_dir"]) / "scratch"
        self.assertEqual(rec["tmpdir"], str(scratch))

    def test_model_effort_and_extra_dirs_are_passed_through(self):
        extra = self.root / "cache"
        extra.mkdir()
        self.run_lane("ok", "--model", "other-model", "--effort", "high", "--add-dir", str(extra))
        argv = json.loads(self.record.read_text())["argv"]
        self.assertEqual(argv[argv.index("-m") + 1], "other-model")
        self.assertIn("model_reasoning_effort=high", argv)
        self.assertIn(str(extra), argv)

    def test_out_of_credits_marks_failed(self):
        code, out, err = self.run_lane("credits")
        self.assertEqual(code, 1)
        lane = self.data()["lanes"]["a"]
        self.assertEqual(lane["state"], "failed")
        self.assertIn("out of credits", lane["note"])

    def test_nonzero_exit_fails_even_with_a_last_message(self):
        code, _, err = self.run_lane("rcfail")
        self.assertEqual(code, 1)
        lane = self.data()["lanes"]["a"]
        self.assertEqual(lane["state"], "failed")
        self.assertIn("rc=3", lane["note"])

    def test_empty_last_message_marks_failed_even_with_rc_zero(self):
        code, _, err = self.run_lane("empty")
        self.assertEqual(code, 1)
        self.assertEqual(self.data()["lanes"]["a"]["state"], "failed")
        self.assertIn("empty", self.data()["lanes"]["a"]["note"])

    def test_timeout_kills_the_run_and_marks_failed(self):
        code, _, err = self.run_lane("hang", "--timeout", "1")
        self.assertEqual(code, 1)
        lane = self.data()["lanes"]["a"]
        self.assertEqual(lane["state"], "failed")
        self.assertIn("timeout", lane["note"])

    def test_cap_blocks_a_third_codex_run(self):
        self.add("b", "codex", ["apps/reconciler/**"])
        self.add("c", "codex", ["tools/**"])
        self.assertEqual(self.cli("set", "b", "--state", "running")[0], 0)
        self.assertEqual(self.cli("set", "c", "--state", "running")[0], 0)
        code, _, err = self.run_lane()
        self.assertEqual(code, 1)
        self.assertIn("cap", err)
        self.assertFalse(self.record.exists())  # codex never started

    def test_a_second_run_of_the_same_lane_is_refused_while_one_holds_the_lock(self):
        run_dir = self.ledger.parent / "runs" / "a"
        run_dir.mkdir(parents=True)
        with open(run_dir / ".lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            code, _, err = self.run_lane()
        self.assertEqual(code, 1)
        self.assertIn("already", err)
        self.assertFalse(self.record.exists(), "codex started although another run held the lane")
        self.assertEqual(self.data()["lanes"]["a"]["state"], "planned")
        self.assertEqual(self.run_lane()[0], 0)  # the lock is released with the first holder

    def test_run_codex_refuses_a_lane_whose_paths_overlap_a_live_lane(self):
        self.add("b", "claude", ["apps/ops/src/**"])
        code, _, err = self.run_lane()
        self.assertEqual(code, 1)
        self.assertIn("overlap", err)
        self.assertFalse(self.record.exists())

    def test_engine_must_be_codex(self):
        self.add("m", "main", ["docs/**"])
        code, _, err = self.cli("run-codex", "m", "--brief", str(self.brief), "--codex-bin", str(self.bin))
        self.assertEqual(code, 1)
        self.assertIn("engine", err)

    def test_missing_codex_binary_fails_closed(self):
        code, _, err = self.cli("run-codex", "a", "--brief", str(self.brief), "--codex-bin", str(self.root / "nope"))
        self.assertEqual(code, 1)
        self.assertEqual(self.data()["lanes"]["a"]["state"], "planned")

    def test_missing_brief_fails_before_launch(self):
        code, _, err = self.cli("run-codex", "a", "--brief", str(self.root / "none.md"), "--codex-bin", str(self.bin))
        self.assertEqual(code, 1)
        self.assertFalse(self.record.exists())


class ConcurrencyTests(RepoCase):
    def test_parallel_adds_lose_no_lane(self):
        self.init()
        env = {k: v for k, v in os.environ.items()}
        procs = [
            subprocess.Popen(
                [sys.executable, "-I", str(SCRIPT), "--ledger", str(self.ledger), "add", f"l{i}",
                 "--engine", "claude", "--own", f"area{i}/**"],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            )
            for i in range(12)
        ]
        errs = [p.communicate()[1] for p in procs]
        self.assertEqual([p.returncode for p in procs], [0] * 12, errs)
        self.assertEqual(len(self.data()["lanes"]), 12)


class StatusTests(RepoCase):
    def test_status_lists_every_lane(self):
        self.init()
        self.add("a", "claude", ["apps/ops/**"], ["port:5433"])
        self.add("b", "codex", ["apps/reconciler/**"])
        code, out, _ = self.cli("status")
        self.assertEqual(code, 0)
        self.assertIn("a", out)
        self.assertIn("codex", out)
        self.assertIn("planned", out)
        code, out, _ = self.cli("status", "--json")
        self.assertEqual(sorted(json.loads(out)["lanes"]), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
