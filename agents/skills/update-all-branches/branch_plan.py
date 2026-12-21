#!/usr/bin/env python3
"""Compute a read-only plan for updating all local branches in a git repository.

For every local (non-base) branch, in parent-first order, reports:
  - its parent (upstream) branch and Gerrit CL status,
  - the fork point (the commit the branch's own changes start from),
  - the number of commits unique to the branch,
  - the planned action: `delete` (CL merged/abandoned) or `rebase` onto a new parent.

The fork points MUST be captured before any branch is deleted, squashed, or rebased,
because deleting/rewriting a parent branch makes it impossible to tell which commits
belong to the child. Save the JSON output and use it for the whole session.

This script never modifies the repository.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

SKILLS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(SKILLS_DIR, "gerrit-change-status"))

BASE_BRANCHES = ["main", "master", "lkgr", "gh-pages"]
CLOSED_STATUSES = ("MERGED", "ABANDONED")
DEFAULT_HOST = "https://chromium-review.googlesource.com"


def find_gclient_root(path: str) -> Optional[str]:
    """Returns the directory containing a `.gclient` file at or above `path`, or None."""
    path = os.path.abspath(path)
    while True:
        if os.path.isfile(os.path.join(path, ".gclient")):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def git(args: List[str], cwd: str, check: bool = False) -> Optional[str]:
    res = subprocess.run(
        ["git"] + args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    if res.returncode != 0:
        if check:
            raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr.strip()}")
        return None
    return res.stdout.strip()


def rev_parse(repo: str, rev: Optional[str]) -> Optional[str]:
    if not rev:
        return None
    return git(["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"], repo)


def is_ancestor(repo: str, ancestor: str, descendant: str) -> bool:
    return (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor, descendant],
            cwd=repo,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        == 0
    )


def branch_config(repo: str) -> Dict[str, Dict[str, str]]:
    """Returns {branch: {key: value}} from all branch.<name>.<key> config entries."""
    out = git(["config", "--get-regexp", r"^branch\."], repo) or ""
    config: Dict[str, Dict[str, str]] = {}
    for line in out.splitlines():
        key, _, value = line.partition(" ")
        name, _, subkey = key[len("branch."):].rpartition(".")
        config.setdefault(name, {})[subkey] = value
    return config


def local_branches(repo: str) -> List[str]:
    out = git(["for-each-ref", "--format=%(refname:short)", "refs/heads/"], repo, check=True)
    return [b for b in (out or "").splitlines() if b]


def upstream_refs(repo: str) -> Dict[str, str]:
    """Returns {branch: full upstream ref} as git resolves it (honoring branch.<b>.remote).

    e.g. `refs/heads/parent` for a local parent, `refs/remotes/origin/main` for a branch
    tracking origin/main. Empty when no upstream is configured or it can't be mapped.
    """
    out = git(["for-each-ref", "--format=%(refname:short) %(upstream)", "refs/heads/"], repo) or ""
    result: Dict[str, str] = {}
    for line in out.splitlines():
        name, _, up = line.partition(" ")
        result[name] = up.strip()
    return result


def short_ref(ref: str) -> str:
    for prefix in ("refs/heads/", "refs/remotes/"):
        if ref.startswith(prefix):
            return ref[len(prefix):]
    return ref


def same_patch(repo: str, last_upload: str, fork_point: str, head: str) -> bool:
    """True if the last uploaded commit carries the same change as fork_point..head.

    `git cl upload` squashes the branch into one commit, so compare that commit's diff
    with the branch's whole diff, ignoring line offsets (i.e. only a rebase happened).
    """
    if not rev_parse(repo, last_upload) or not rev_parse(repo, f"{last_upload}^"):
        return False

    def changed_lines(a: str, b: str) -> Optional[List[str]]:
        out = git(["diff", "--no-color", "--unified=0", a, b], repo)
        if out is None:
            return None
        return [
            l for l in out.splitlines()
            if l[:1] in "+-" and not l.startswith(("+++", "---"))
        ]

    uploaded = changed_lines(f"{last_upload}^", last_upload)
    local = changed_lines(fork_point, head)
    return uploaded is not None and uploaded == local


def compute_fork_point(
    repo: str, head: Optional[str], parent_ref: Optional[str], cfg_base: Optional[str]
) -> Tuple[Optional[str], Optional[str]]:
    """Returns (fork_point, source): where the branch's own commits start.

    Mirrors depot_tools' git_common.get_or_create_merge_base(): the merge-base with the
    actual upstream ref is the default. A recorded `branch.<b>.base` only wins when it is
    *newer* than that merge-base (i.e. a descendant of it, as happens after a stacked
    parent was rebased or squashed). A base that is an ancestor of the merge-base is stale
    (left over from an earlier rebase) and would wrongly pull upstream commits into the
    branch, so it is ignored.
    """
    if not head:
        return None, None
    base = cfg_base if cfg_base and is_ancestor(repo, cfg_base, head) else None
    mb = git(["merge-base", parent_ref, head], repo) if parent_ref else None
    if mb:
        if base and base != mb and is_ancestor(repo, mb, base):
            return base, "branch.base"
        return mb, f"merge-base({short_ref(parent_ref)})"
    if base:
        return base, "branch.base"
    return None, None


def parent_of(name: str, cfg: Dict[str, str]) -> Optional[str]:
    """Returns the upstream branch name (local name, or base name for remote bases)."""
    merge = cfg.get("merge")
    if not merge:
        return None
    short = merge[len("refs/heads/"):] if merge.startswith("refs/heads/") else merge
    return short


def local_parent_of(upstream_ref: str, cfg: Dict[str, str]) -> Optional[str]:
    """Returns the local parent branch name for ordering, or None for remote upstreams."""
    if upstream_ref.startswith("refs/heads/"):
        return upstream_ref[len("refs/heads/"):]
    if not upstream_ref and cfg.get("remote", ".") == ".":
        return parent_of("", cfg)
    return None


def topo_sort(branches: List[str], parents: Dict[str, Optional[str]]) -> List[str]:
    branch_set = set(branches)
    result: List[str] = []
    visited: set = set()
    visiting: set = set()

    def visit(b: str) -> None:
        if b in visited or b in visiting:
            return
        visiting.add(b)
        p = parents.get(b)
        if p in branch_set:
            visit(p)
        visiting.discard(b)
        visited.add(b)
        result.append(b)

    for b in sorted(branches):
        visit(b)
    return result


def query_statuses(issues: Dict[str, str], hosts: Dict[str, str]) -> Dict[str, Dict[str, Any]]:
    """Returns {cl_number: gerrit change detail}, grouped by Gerrit host."""
    try:
        from gerrit_change_status import query_cl_details_batch  # type: ignore
    except ImportError as exc:
        print(f"Warning: could not import gerrit_change_status: {exc}", file=sys.stderr)
        return {}
    by_host: Dict[str, List[str]] = {}
    for branch, issue in issues.items():
        by_host.setdefault(hosts.get(branch) or DEFAULT_HOST, []).append(issue)
    details: Dict[str, Dict[str, Any]] = {}
    for host, cl_ids in by_host.items():
        details.update(query_cl_details_batch(host, sorted(set(cl_ids))) or {})
    return details


def build_plan(repo: str, offline: bool) -> Dict[str, Any]:
    repo = git(["rev-parse", "--show-toplevel"], repo, check=True) or repo
    gclient = find_gclient_root(repo) is not None
    all_branches = local_branches(repo)
    local_bases = [b for b in BASE_BRANCHES if b in all_branches]
    remote_bases = [f"origin/{b}" for b in BASE_BRANCHES if rev_parse(repo, f"refs/remotes/origin/{b}")]
    if gclient:
        # gclient (Chromium) checkouts keep no local base branches: rebase onto origin/*.
        present_bases = remote_bases
        default_base = "origin/main" if "origin/main" in remote_bases else (remote_bases[0] if remote_bases else None)
    else:
        present_bases = local_bases
        default_base = "main" if "main" in local_bases else (local_bases[0] if local_bases else None)
    default_base_ref = None
    if default_base:
        default_base_ref = f"refs/remotes/{default_base}" if gclient else f"refs/heads/{default_base}"
    cfg = branch_config(repo)
    ups = upstream_refs(repo)
    branches = [b for b in all_branches if b not in BASE_BRANCHES]

    parents = {b: local_parent_of(ups.get(b, ""), cfg.get(b, {})) for b in branches}
    order = topo_sort(branches, parents)

    issues = {b: cfg[b]["gerritissue"] for b in branches if cfg.get(b, {}).get("gerritissue")}
    hosts = {b: cfg[b].get("gerritserver", DEFAULT_HOST) for b in issues}
    details = {} if offline else query_statuses(issues, hosts)

    plan_notes: List[str] = []
    if gclient and local_bases:
        plan_notes.append(
            f"local base branch(es) {', '.join(local_bases)} exist but are not maintained in gclient "
            f"checkouts (arborist only updates origin/*); branches tracking them are retargeted "
            f"to origin/*. Consider deleting them."
        )

    entries: List[Dict[str, Any]] = []
    deleted: set = set()
    for b in order:
        bcfg = cfg.get(b, {})
        head = rev_parse(repo, f"refs/heads/{b}")
        parent = parents[b]
        upstream_ref = ups.get(b) or ""
        notes: List[str] = []

        # Classify the upstream using the ref git actually resolves (honors branch.<b>.remote).
        #   local_parent: a local, non-base branch (stacked CL) -> rebase onto it.
        #   base:         a base branch (main/lkgr/...) on a remote or locally.
        #   foreign:      any other ref (e.g. refs/branch-heads/NNNN) -> skip.
        kind, base_name = None, None
        if upstream_ref.startswith("refs/heads/"):
            name = upstream_ref[len("refs/heads/"):]
            if name in BASE_BRANCHES:
                kind, base_name = "base", name
            else:
                kind, parent = "local_parent", name
        elif upstream_ref.startswith("refs/remotes/"):
            tail = upstream_ref.split("/")[-1]
            kind = "base" if tail in BASE_BRANCHES and upstream_ref.count("/") == 3 else "foreign"
            base_name = tail if kind == "base" else None
        elif bcfg.get("merge"):
            merge = bcfg["merge"]
            if bcfg.get("remote", ".") == "." and merge.startswith("refs/heads/"):
                # Local parent branch that no longer exists.
                kind, parent = "local_parent", merge[len("refs/heads/"):]
            else:
                kind, upstream_ref = "foreign", merge

        # Pick the base to rebase onto when the upstream is a base branch.
        base_target, base_target_ref = default_base, default_base_ref
        if kind == "base":
            if gclient and rev_parse(repo, f"refs/remotes/origin/{base_name}"):
                base_target, base_target_ref = f"origin/{base_name}", f"refs/remotes/origin/{base_name}"
                if upstream_ref.startswith("refs/heads/"):
                    notes.append(f"tracks unmaintained local '{base_name}'; retargeting to origin/{base_name}")
            elif not gclient and base_name in local_bases:
                base_target, base_target_ref = base_name, f"refs/heads/{base_name}"
            elif upstream_ref.startswith("refs/remotes/"):
                base_target, base_target_ref = short_ref(upstream_ref), upstream_ref

        # Fork point against the ref the branch really tracks (never a stale local base).
        if kind == "local_parent":
            fork_ref = f"refs/heads/{parent}" if parent in all_branches else default_base_ref
        elif kind == "base":
            fork_ref = base_target_ref
        elif kind == "foreign":
            fork_ref = upstream_ref if rev_parse(repo, upstream_ref) else None
        else:
            fork_ref = default_base_ref
        cfg_base = rev_parse(repo, bcfg.get("base"))
        fork_point, fork_source = compute_fork_point(repo, head, fork_ref, cfg_base)

        commits: List[str] = []
        if fork_point:
            log = git(["log", "--format=%h %s", "--reverse", f"{fork_point}..refs/heads/{b}"], repo)
            commits = [c for c in (log or "").splitlines() if c]

        issue = issues.get(b)
        detail = details.get(issue, {}) if issue else {}
        status = detail.get("status") if detail else None
        last_upload = bcfg.get("last-upload-hash")
        unuploaded = bool(issue and last_upload and head and last_upload != head)
        if unuploaded and last_upload and fork_point and same_patch(repo, last_upload, fork_point, head):
            unuploaded = False  # Same change, only rebased since the last upload.

        if status in CLOSED_STATUSES:
            action, new_parent = "delete", None
            deleted.add(b)
            if unuploaded:
                notes.append("HEAD differs from last-upload-hash: local changes were never uploaded; confirm before deleting")
        elif kind == "foreign":
            action, new_parent = "skip", None
            notes.append(f"tracks '{short_ref(upstream_ref)}', which is not a base branch; not rebased")
        else:
            action = "rebase"
            if kind == "local_parent" and parent in all_branches and parent not in deleted:
                new_parent = parent
            elif kind == "base":
                new_parent = base_target
            else:
                new_parent = default_base
                if kind == "local_parent" and parent in deleted:
                    notes.append(f"parent '{parent}' will be deleted; reparenting onto {default_base}")
                elif kind == "local_parent":
                    notes.append(f"parent '{parent}' does not exist; using {default_base}")
                else:
                    notes.append(f"no upstream configured; using {default_base}")
            if issue and not offline and not detail:
                notes.append(f"could not fetch status for CL {issue}")
            if not fork_point or not new_parent:
                action = "skip"
                notes.append("could not determine fork point" if not fork_point else "no base branch to rebase onto")
            elif not commits:
                notes.append("branch has no commits of its own")

        entries.append(
            {
                "branch": b,
                "parent": parent if kind == "local_parent" else (short_ref(upstream_ref) or None),
                "action": action,
                "new_parent": new_parent,
                "head": head,
                "fork_point": fork_point,
                "fork_source": fork_source,
                "commit_count": len(commits),
                "commits": commits,
                "gerritissue": issue,
                "cl_status": status,
                "cl_subject": detail.get("subject") if detail else None,
                "unuploaded_changes": unuploaded,
                "notes": notes,
            }
        )

    return {
        "repo_root": repo,
        "current_branch": git(["branch", "--show-current"], repo),
        "gclient_checkout": gclient,
        "base_branches": present_bases,
        "default_base": default_base,
        "notes": plan_notes,
        "branches": entries,
    }


def format_text(plan: Dict[str, Any]) -> str:
    lines = [
        f"Repository: {plan['repo_root']}  (current branch: {plan['current_branch'] or 'detached'})",
        f"Base branches: {', '.join(plan['base_branches'])}"
        + ("  (gclient checkout: remote-tracking bases only)" if plan.get("gclient_checkout") else ""),
    ]
    for n in plan.get("notes", []):
        lines.append(f"note: {n}")
    lines.append("")
    for e in plan["branches"]:
        cl = f"CL {e['gerritissue']} [{e['cl_status'] or '?'}]" if e["gerritissue"] else "no CL"
        if e["action"] == "delete":
            what = "DELETE"
        elif e["action"] == "rebase":
            what = f"REBASE onto {e['new_parent']}"
            if e["commit_count"] >= 2:
                what += f" (squash {e['commit_count']} commits first)"
        else:
            what = "SKIP"
        fork = (e["fork_point"] or "?")[:12]
        lines.append(f"- {e['branch']}: {what}; parent={e['parent']}; {cl}; fork={fork}; commits={e['commit_count']}")
        for n in e["notes"]:
            lines.append(f"    note: {n}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-C", "--repo", default=".", help="Path to the git repository (default: .)")
    parser.add_argument("--offline", action="store_true", help="Do not query Gerrit for CL status.")
    parser.add_argument("--format", choices=["json", "text"], default="text")
    parser.add_argument("--output", help="Also write the JSON plan to this file.")
    args = parser.parse_args()

    try:
        plan = build_plan(args.repo, args.offline)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(plan, f, indent=2)
            f.write("\n")
    print(json.dumps(plan, indent=2) if args.format == "json" else format_text(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
