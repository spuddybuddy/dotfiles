#!/usr/bin/env python3
"""Unit tests for branch_plan.py."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest

import branch_plan as bp

# Hermetic git: ignore system/global config (e.g. `git secrets` commit hooks on gLinux).
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
os.environ["GIT_CONFIG_GLOBAL"] = os.devnull


def _git(repo: str, *args: str) -> str:
    res = subprocess.run(
        ["git"] + list(args),
        cwd=repo,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    return res.stdout.strip()


class BranchPlanTest(unittest.TestCase):
    """A gclient checkout with an origin remote and a stale local `main`."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        root = self.tmpdir.name
        self.origin = os.path.join(root, "origin.git")
        self.checkout = os.path.join(root, "checkout")
        self.repo = os.path.join(self.checkout, "src")
        os.makedirs(self.repo)
        with open(os.path.join(self.checkout, ".gclient"), "w", encoding="utf-8") as f:
            f.write("solutions = []\n")

        _git(root, "init", "--bare", "-b", "main", self.origin)
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "Test User")
        _git(self.repo, "config", "user.email", "test@chromium.org")
        _git(self.repo, "remote", "add", "origin", self.origin)

        # origin/main history: m1 -> m2 -> ... -> m5. Local `main` stays stale at m1.
        self.m = [self._commit("m1.txt", "Main 1")]
        _git(self.repo, "push", "-q", "origin", "main")
        _git(self.repo, "checkout", "-q", "--detach")
        for i in range(2, 6):
            self.m.append(self._commit(f"m{i}.txt", f"Main {i}"))
        _git(self.repo, "push", "-q", "origin", "HEAD:main")
        _git(self.repo, "fetch", "-q", "origin")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _commit(self, relpath: str, message: str) -> str:
        with open(os.path.join(self.repo, relpath), "w", encoding="utf-8") as f:
            f.write(message + "\n")
        _git(self.repo, "add", relpath)
        _git(self.repo, "commit", "-q", "-m", message)
        return _git(self.repo, "rev-parse", "HEAD")

    def _branch(self, name: str, start: str, upstream: str, files: int = 1) -> str:
        _git(self.repo, "checkout", "-q", "-b", name, start)
        if upstream.startswith("origin/"):
            _git(self.repo, "branch", "-q", f"--set-upstream-to={upstream}", name)
        else:
            _git(self.repo, "config", f"branch.{name}.remote", ".")
            _git(self.repo, "config", f"branch.{name}.merge", f"refs/heads/{upstream}")
        head = ""
        for i in range(files):
            head = self._commit(f"{name}_{i}.cc", f"{name} change {i}")
        return head

    def _entry(self, plan, name):
        return next(e for e in plan["branches"] if e["branch"] == name)

    def test_stale_branch_base_older_than_merge_base_is_ignored(self) -> None:
        # Regression: branch.<b>.base pointed at an old origin/main commit (m2) left over
        # from an earlier rebase; the branch really forks at m4. The old code trusted the
        # stale base and reported every upstream commit since m2 as the branch's own.
        self._branch("feature", self.m[3], "origin/main")
        _git(self.repo, "config", "branch.feature.base", self.m[1])
        plan = bp.build_plan(self.repo, offline=True)
        e = self._entry(plan, "feature")
        self.assertEqual(e["fork_point"], self.m[3])
        self.assertEqual(e["commit_count"], 1)
        self.assertEqual(e["fork_source"], "merge-base(origin/main)")
        self.assertEqual(e["new_parent"], "origin/main")
        self.assertEqual(e["action"], "rebase")

    def test_tracks_origin_main_not_stale_local_main(self) -> None:
        # Regression: with no branch.base, the old code used merge-base with the stale
        # local `main` (m1) even though the branch tracks origin/main.
        self._branch("feature", self.m[3], "origin/main")
        plan = bp.build_plan(self.repo, offline=True)
        e = self._entry(plan, "feature")
        self.assertEqual(e["fork_point"], self.m[3])
        self.assertEqual(e["commit_count"], 1)
        self.assertEqual(plan["default_base"], "origin/main")
        self.assertTrue(plan["gclient_checkout"])
        self.assertTrue(any("not maintained" in n for n in plan["notes"]))

    def test_branch_tracking_local_main_is_retargeted_to_origin_main(self) -> None:
        self._branch("feature", self.m[3], "main")
        plan = bp.build_plan(self.repo, offline=True)
        e = self._entry(plan, "feature")
        self.assertEqual(e["new_parent"], "origin/main")
        self.assertEqual(e["fork_point"], self.m[3])
        self.assertTrue(any("retargeting to origin/main" in n for n in e["notes"]))

    def test_newer_branch_base_wins_after_parent_was_rebased(self) -> None:
        parent_old = self._branch("parent", self.m[1], "origin/main")
        self._branch("child", parent_old, "parent")
        _git(self.repo, "config", "branch.child.base", parent_old)
        # Rewrite the parent (rebase onto m5): merge-base(parent, child) drops to m2.
        _git(self.repo, "rebase", "-q", "--onto", self.m[4], self.m[1], "parent")
        plan = bp.build_plan(self.repo, offline=True)
        e = self._entry(plan, "child")
        self.assertEqual(e["fork_point"], parent_old)
        self.assertEqual(e["fork_source"], "branch.base")
        self.assertEqual(e["commit_count"], 1)
        self.assertEqual(e["new_parent"], "parent")
        order = [x["branch"] for x in plan["branches"]]
        self.assertLess(order.index("parent"), order.index("child"))

    def test_release_branch_tracking_foreign_ref_is_skipped(self) -> None:
        _git(self.repo, "update-ref", "refs/branch-heads/8078", self.m[2])
        _git(self.repo, "checkout", "-q", "-b", "branch-8078", self.m[2])
        _git(self.repo, "config", "branch.branch-8078.remote", "origin")
        _git(self.repo, "config", "branch.branch-8078.merge", "refs/branch-heads/8078")
        plan = bp.build_plan(self.repo, offline=True)
        e = self._entry(plan, "branch-8078")
        self.assertEqual(e["action"], "skip")
        self.assertIsNone(e["new_parent"])

    def test_squashed_multi_commit_branch_counts_all_commits(self) -> None:
        self._branch("feature", self.m[3], "origin/main", files=3)
        plan = bp.build_plan(self.repo, offline=True)
        self.assertEqual(self._entry(plan, "feature")["commit_count"], 3)

    def test_rebased_since_upload_is_not_flagged_unuploaded(self) -> None:
        uploaded = self._branch("feature", self.m[1], "origin/main")
        _git(self.repo, "config", "branch.feature.gerritissue", "123")
        _git(self.repo, "config", "branch.feature.last-upload-hash", uploaded)
        _git(self.repo, "rebase", "-q", self.m[4], "feature")
        plan = bp.build_plan(self.repo, offline=True)
        self.assertFalse(self._entry(plan, "feature")["unuploaded_changes"])

    def test_non_gclient_checkout_uses_local_main(self) -> None:
        os.remove(os.path.join(self.checkout, ".gclient"))
        _git(self.repo, "branch", "-f", "main", self.m[4])
        self._branch("feature", self.m[3], "main")
        plan = bp.build_plan(self.repo, offline=True)
        e = self._entry(plan, "feature")
        self.assertFalse(plan["gclient_checkout"])
        self.assertEqual(plan["default_base"], "main")
        self.assertEqual(e["new_parent"], "main")
        self.assertEqual(e["fork_point"], self.m[3])


if __name__ == "__main__":
    unittest.main()
