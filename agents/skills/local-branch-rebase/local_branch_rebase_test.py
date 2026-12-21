#!/usr/bin/env python3
"""Unit tests for local_branch_rebase.py."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from unittest import mock

import local_branch_rebase as lbr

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


class LocalBranchRebaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.repo = self.tmpdir.name
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "Test User")
        _git(self.repo, "config", "user.email", "test@chromium.org")

        # Initial commit on main (c1)
        self._commit_file("README.md", "base\n", "Initial commit on main")
        self.c1_main = _git(self.repo, "rev-parse", "HEAD")

        # Advance main to c2
        self._commit_file("main_only.txt", "main update\n", "Advance main")
        self.c2_main = _git(self.repo, "rev-parse", "HEAD")

        # Create lkgr at c2 and advance it to c3
        _git(self.repo, "checkout", "-b", "lkgr", "main")
        self._commit_file("lkgr_only.txt", "lkgr update\n", "Advance lkgr")
        self.c3_lkgr = _git(self.repo, "rev-parse", "HEAD")

        # Return to c1 to create an untracked feature branch (simulating plain `git checkout -b`)
        _git(self.repo, "checkout", "-b", "my-feature", self.c1_main)
        self._commit_file("feature.cc", "int x = 1;\n", "Add feature")
        self.feature_orig = _git(self.repo, "rev-parse", "HEAD")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _commit_file(self, relpath: str, content: str, message: str) -> str:
        full_path = os.path.join(self.repo, relpath)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "w", encoding="utf-8") as f:
            f.write(content)
        _git(self.repo, "add", relpath)
        _git(self.repo, "commit", "-m", message)
        return _git(self.repo, "rev-parse", "HEAD")

    def test_default_rebase_onto_main_sets_tracking_and_base_config(self) -> None:
        result = lbr.rebase_and_update_branch(
            cwd=self.repo,
            offline=True,
        )
        self.assertEqual(result.branch, "my-feature")
        self.assertEqual(result.upstream, "main")
        self.assertEqual(result.upstream_sha, self.c2_main)
        self.assertNotEqual(result.new_head, self.feature_orig)
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD^"), self.c2_main)

        self.assertEqual(_git(self.repo, "config", "branch.my-feature.remote"), ".")
        self.assertEqual(
            _git(self.repo, "config", "branch.my-feature.merge"), "refs/heads/main"
        )
        self.assertEqual(
            _git(self.repo, "config", "branch.my-feature.base"), self.c2_main
        )
        self.assertEqual(
            _git(self.repo, "config", "branch.my-feature.base-upstream"),
            "main",
        )

    def test_switch_to_branch_and_rebase_onto_lkgr(self) -> None:
        # Checkout main first so script must switch to `my-feature` before rebasing onto `lkgr`
        _git(self.repo, "checkout", "main")
        result = lbr.rebase_and_update_branch(
            cwd=self.repo,
            branch="my-feature",
            upstream="lkgr",
            offline=True,
        )
        self.assertEqual(result.switched_from, "main")
        self.assertEqual(
            _git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"), "my-feature"
        )
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD^"), self.c3_lkgr)
        self.assertEqual(_git(self.repo, "config", "branch.my-feature.remote"), ".")
        self.assertEqual(
            _git(self.repo, "config", "branch.my-feature.merge"), "refs/heads/lkgr"
        )
        self.assertEqual(
            _git(self.repo, "config", "branch.my-feature.base"), self.c3_lkgr
        )
        self.assertEqual(
            _git(self.repo, "config", "branch.my-feature.base-upstream"),
            "lkgr",
        )

    def test_unstack_from_parent_feature_branch_onto_other_local_branch(self) -> None:
        # Create parent-branch with a commit not on main or lkgr
        _git(self.repo, "checkout", "-b", "parent-branch", self.c1_main)
        parent_sha = self._commit_file("parent.cc", "parent\n", "Parent commit")

        # Stack child-branch on parent-branch and set depot_tools base metadata
        _git(self.repo, "checkout", "-b", "child-branch", "parent-branch")
        self._commit_file("child.cc", "child\n", "Child commit")
        _git(self.repo, "config", "branch.child-branch.remote", ".")
        _git(
            self.repo,
            "config",
            "branch.child-branch.merge",
            "refs/heads/parent-branch",
        )
        _git(self.repo, "config", "branch.child-branch.base", parent_sha)
        _git(
            self.repo,
            "config",
            "branch.child-branch.base-upstream",
            "refs/heads/parent-branch",
        )

        # Create another local branch `new-parent` off main
        _git(self.repo, "checkout", "-b", "new-parent", "main")
        new_parent_sha = self._commit_file("new_parent.cc", "new\n", "New parent")

        # Rebase `child-branch` onto `new-parent`: should transplant ONLY child.cc (not parent.cc!)
        result = lbr.rebase_and_update_branch(
            cwd=self.repo,
            branch="child-branch",
            upstream="new-parent",
            offline=True,
        )
        self.assertEqual(result.used_onto_base, parent_sha)
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD^"), new_parent_sha)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "parent.cc")))
        self.assertTrue(os.path.exists(os.path.join(self.repo, "child.cc")))
        self.assertTrue(os.path.exists(os.path.join(self.repo, "new_parent.cc")))
        self.assertEqual(
            _git(self.repo, "config", "branch.child-branch.merge"),
            "refs/heads/new-parent",
        )
        self.assertEqual(
            _git(self.repo, "config", "branch.child-branch.base"), new_parent_sha
        )
        self.assertEqual(
            _git(self.repo, "config", "branch.child-branch.base-upstream"),
            "new-parent",
        )

    def test_syncs_and_preserves_gerrit_config_keys(self) -> None:
        _git(self.repo, "config", "branch.my-feature.gerritissue", "8546218")
        _git(
            self.repo,
            "config",
            "branch.my-feature.gerritserver",
            "https://chromium-review.googlesource.com",
        )
        _git(self.repo, "config", "branch.my-feature.gerritpatchset", "3")
        _git(
            self.repo,
            "config",
            "branch.my-feature.gerritsquashhash",
            "1111111111111111111111111111111111111111",
        )
        _git(
            self.repo,
            "config",
            "branch.my-feature.last-upload-hash",
            self.feature_orig,
        )

        with mock.patch.object(
            lbr,
            "query_gerrit_current_revision",
            return_value=(4, "2222222222222222222222222222222222222222"),
        ):
            result = lbr.rebase_and_update_branch(
                cwd=self.repo,
                branch="my-feature",
                upstream="main",
                offline=False,
            )

        self.assertTrue(result.gerrit_synced)
        self.assertEqual(_git(self.repo, "config", "branch.my-feature.gerritissue"), "8546218")
        self.assertEqual(_git(self.repo, "config", "branch.my-feature.gerritpatchset"), "4")
        self.assertEqual(
            _git(self.repo, "config", "branch.my-feature.gerritsquashhash"),
            "2222222222222222222222222222222222222222",
        )
        self.assertEqual(
            _git(self.repo, "config", "branch.my-feature.last-upload-hash"),
            self.feature_orig,
        )

    def test_dry_run_makes_no_mutations(self) -> None:
        result = lbr.rebase_and_update_branch(
            cwd=self.repo,
            branch="my-feature",
            upstream="lkgr",
            offline=True,
            dry_run=True,
        )
        self.assertTrue(result.dry_run)
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD"), self.feature_orig)
        self.assertIsNone(lbr.get_branch_config_value(self.repo, "my-feature", "base"))


class GclientCheckoutRebaseTest(unittest.TestCase):
    """In gclient checkouts, base branches resolve to origin/* instead of local branches."""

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

        self.c1 = self._commit_file("README.md", "base\n", "c1")
        _git(self.repo, "push", "-q", "origin", "main", "main:lkgr")
        # Feature branch tracking origin/main, forked at c1.
        _git(self.repo, "checkout", "-q", "-b", "my-feature", "--track", "origin/main")
        self.feature_orig = self._commit_file("feature.cc", "int x = 1;\n", "Add feature")
        # Advance origin/main and origin/lkgr remotely; the local `main` stays stale at c1.
        _git(self.repo, "checkout", "-q", "--detach", self.c1)
        self.c2 = self._commit_file("main_only.txt", "main\n", "c2")
        _git(self.repo, "push", "-q", "origin", "HEAD:main", "HEAD:lkgr")
        self.c3 = self._commit_file("main_only2.txt", "main2\n", "c3")
        _git(self.repo, "push", "-q", "origin", "HEAD:main")
        _git(self.repo, "fetch", "-q", "origin")
        _git(self.repo, "checkout", "-q", "my-feature")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _commit_file(self, relpath: str, content: str, message: str) -> str:
        with open(os.path.join(self.repo, relpath), "w", encoding="utf-8") as f:
            f.write(content)
        _git(self.repo, "add", relpath)
        _git(self.repo, "commit", "-q", "-m", message)
        return _git(self.repo, "rev-parse", "HEAD")

    def _assert_tracks_remote(self, name: str, sha: str) -> None:
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD^"), sha)
        self.assertEqual(_git(self.repo, "config", "branch.my-feature.remote"), "origin")
        self.assertEqual(_git(self.repo, "config", "branch.my-feature.merge"), f"refs/heads/{name}")
        self.assertEqual(_git(self.repo, "config", "branch.my-feature.base"), sha)
        self.assertEqual(
            _git(self.repo, "config", "branch.my-feature.base-upstream"), f"origin/{name}"
        )
        self.assertEqual(
            _git(self.repo, "rev-parse", "--abbrev-ref", "my-feature@{upstream}"), f"origin/{name}"
        )

    def test_default_upstream_is_origin_main(self) -> None:
        result = lbr.rebase_and_update_branch(cwd=self.repo, offline=True)
        self.assertEqual(result.upstream, "origin/main")
        self.assertEqual(result.upstream_ref, "refs/remotes/origin/main")
        self._assert_tracks_remote("main", self.c3)

    def test_main_resolves_to_origin_main_even_if_stale_local_main_exists(self) -> None:
        self.assertTrue(lbr.local_branch_exists(self.repo, "main"))  # stale at c1
        lbr.rebase_and_update_branch(cwd=self.repo, upstream="main", offline=True)
        self._assert_tracks_remote("main", self.c3)

    def test_lkgr_resolves_to_origin_lkgr_without_creating_local_lkgr(self) -> None:
        lbr.rebase_and_update_branch(cwd=self.repo, upstream="lkgr", offline=True)
        self._assert_tracks_remote("lkgr", self.c2)
        self.assertFalse(lbr.local_branch_exists(self.repo, "lkgr"))

    def test_local_parent_branch_still_supported(self) -> None:
        _git(self.repo, "checkout", "-q", "-b", "parent", "origin/main")
        parent_sha = self._commit_file("parent.cc", "p\n", "Parent")
        lbr.rebase_and_update_branch(
            cwd=self.repo, branch="my-feature", upstream="parent", offline=True
        )
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD^"), parent_sha)
        self.assertEqual(_git(self.repo, "config", "branch.my-feature.remote"), ".")
        self.assertEqual(_git(self.repo, "config", "branch.my-feature.base-upstream"), "parent")

    def test_non_gclient_repo_falls_back_to_origin_when_no_local_branch(self) -> None:
        os.remove(os.path.join(self.checkout, ".gclient"))
        _git(self.repo, "branch", "-D", "main")
        result = lbr.rebase_and_update_branch(cwd=self.repo, offline=True)
        self.assertEqual(result.upstream, "origin/main")
        self._assert_tracks_remote("main", self.c3)


if __name__ == "__main__":
    unittest.main()
