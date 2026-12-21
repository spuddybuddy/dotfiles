---
name: local-branch-rebase
description: >
  Rebase a local git branch onto an upstream branch (default: origin/main in gclient/Chromium checkouts, or local main elsewhere; or origin/lkgr or a stacked parent branch) and update tracking and Gerrit metadata in .git/config so depot_tools and git map-branches stay accurate.
---

# Local Branch Rebase

This skill rebases a local branch onto an upstream branch and synchronizes all branch tracking
and Gerrit entries in `.git/config`. The upstream can be:

- a **remote-tracking base branch**: `origin/main` (the default in gclient / Chromium
  checkouts) or `origin/lkgr`, or
- a **local branch**, such as a stacked parent CL branch (or local `main` in non-gclient repos).

## Base Branches in gclient (Chromium) Checkouts

A checkout is a gclient checkout when a `.gclient` file exists in the repository root or any
parent directory. Chromium checkouts **do not keep local `main` / `lkgr` branches**. Branches
track `origin/main` / `origin/lkgr` directly, as depot_tools' `git new-branch` does. So in
gclient checkouts:

- The default upstream is `origin/main`.
- `main`, `master` and `lkgr` resolve to `origin/main`, `origin/master` and `origin/lkgr`, even
  if a stale local branch with that name exists. The script never creates or updates local base
  branches.
- Any other name is a local branch (e.g. a stacked parent CL branch).

Outside gclient checkouts, a local branch of the given name wins, falling back to
`origin/<name>`. The default upstream there is local `main`.

## Why This Matters in Chromium / `depot_tools`

When branches are created with plain `git checkout -b <branch>` or rebased manually onto a
different upstream, `.git/config` drifts out of sync with `depot_tools`:
- `branch.<branch>.remote` / `branch.<branch>.merge` may be unset or point to the wrong upstream
- `branch.<branch>.base-upstream` may not match the branch's upstream. depot_tools compares it
  with `git rev-parse --abbrev-ref <branch>@{upstream}` (e.g. `origin/main` or `parent-branch`)
  and ignores `branch.<branch>.base` when they differ.
- `branch.<branch>.base` remains pinned to the stale pre-rebase upstream commit SHA instead of
  the new upstream commit
- If `branch.<branch>.base` already recorded an earlier stacked parent branch commit, plain
  `git rebase <new_upstream>` can accidentally replay commits from the old parent branch instead
  of transplanting only `<base>..<branch>`
- Associated Gerrit CL keys (`gerritserver`, `gerritpatchset`, `gerritsquashhash`,
  `last-upload-hash`) may be out of date with Gerrit

## When to Activate

Activate this skill when the user:
- Asks to rebase a local branch or CL onto `main` / `origin/main` (default), `lkgr`, or another
  local branch.
- Wants to reparent / unstack / move a local branch from one upstream branch to another.
- Asks to update or fix `.git/config` tracking/base/Gerrit hashes for a local branch after or
  alongside a rebase.

## Tool Location (Mac and Cloudtop / gLinux)

[local_branch_rebase.py](local_branch_rebase.py) lives in the dotfiles checkout at
`~/github/spuddybuddy/dotfiles/agents/skills/local-branch-rebase/local_branch_rebase.py` on both
machines:

| Machine | Absolute path |
| :--- | :--- |
| Mac | `/Users/mfoltz/github/spuddybuddy/dotfiles/agents/skills/local-branch-rebase/local_branch_rebase.py` |
| Cloudtop (gLinux) | `/usr/local/google/home/mfoltz/github/spuddybuddy/dotfiles/agents/skills/local-branch-rebase/local_branch_rebase.py` |

The commands below use `~`, which the shell expands correctly on either machine.

## Workflow

### 1. Rebase onto the Default Upstream (Current Branch)

When the user asks to rebase the current branch without specifying an upstream, the default is
used (`origin/main` in gclient checkouts, local `main` elsewhere):

```bash
python3 ~/github/spuddybuddy/dotfiles/agents/skills/local-branch-rebase/local_branch_rebase.py
```

### 2. Rebase onto `lkgr` or Another Branch

Pass the target upstream either positionally or with `--upstream`:

```bash
# Rebase onto lkgr (origin/lkgr in gclient checkouts):
python3 ~/github/spuddybuddy/dotfiles/agents/skills/local-branch-rebase/local_branch_rebase.py lkgr

# Rebase onto another local branch (e.g., stacking onto a parent CL branch):
python3 ~/github/spuddybuddy/dotfiles/agents/skills/local-branch-rebase/local_branch_rebase.py parent-feature-branch
```

### 3. Switch to a Specific Branch First, Then Rebase onto Upstream

If you are not currently on the target feature branch, pass `--branch <branch>`. The script
checks out `<branch>` first (ignoring dirty submodule pointers), rebases it onto `<upstream>`,
and updates `.git/config`:

```bash
python3 ~/github/spuddybuddy/dotfiles/agents/skills/local-branch-rebase/local_branch_rebase.py \
  --branch webmcp-executetool-domexceptions \
  --upstream origin/main
```

If the branch is checked out in another git worktree (e.g. a Rift workspace), run the script
in that worktree with `-C <worktree>`; git won't check out the same branch twice.

### 4. Finish Updating `.git/config` After Resolving Rebase Conflicts

If a rebase stops with merge conflicts, resolve the conflicts, run `git rebase --continue`, and
then run with `--update-config-only` to write the updated tracking and Gerrit keys into
`.git/config`:

```bash
python3 ~/github/spuddybuddy/dotfiles/agents/skills/local-branch-rebase/local_branch_rebase.py \
  --branch <branch> \
  --upstream origin/main \
  --update-config-only
```

## What Steps and `.git/config` Entries Are Executed

Following the depot_tools branch tracking conventions:

1. **Checkout & Set Upstream Tracking**:
   ```bash
   git checkout <branch>
   git branch --set-upstream-to=<upstream> <branch>
   ```
   - Remote-tracking upstream `origin/<name>`: `branch.<branch>.remote = origin`,
     `branch.<branch>.merge = refs/heads/<name>`.
   - Local upstream `<name>`: `branch.<branch>.remote = .`,
     `branch.<branch>.merge = refs/heads/<name>`.

2. **Rebase onto `<upstream>`**:
   - Standard case: `git rebase <upstream-ref>`
   - Unstacking from an unmerged parent feature branch (`branch.<branch>.base` not an ancestor
     of `<upstream>`), or with `--old-base`: `git rebase --onto <upstream-ref> <old_base> <branch>`

3. **Synchronize `.git/config` Entries (`[branch "<branch>"]`)**:
   - `branch.<branch>.remote` → `origin` (remote-tracking upstream) or `.` (local upstream)
   - `branch.<branch>.merge` → `refs/heads/<name>`
   - `branch.<branch>.base` → the upstream's commit SHA
   - `branch.<branch>.base-upstream` → the abbreviated upstream (`origin/main`, `origin/lkgr`,
     or `<local-branch>`), matching `git rev-parse --abbrev-ref <branch>@{upstream}`
   - If `branch.<branch>.gerritissue` exists:
     - Ensures `branch.<branch>.gerritserver` is set (`https://chromium-review.googlesource.com`).
     - Queries Gerrit (`vpython3 ~/depot_tools/gerrit_client.py rawapi --host <host> --path "changes/<cl>?o=CURRENT_REVISION"`) to keep `branch.<branch>.gerritpatchset` and `branch.<branch>.gerritsquashhash` synced with the CL's current server revision.
     - Preserves `branch.<branch>.last-upload-hash` and reports if local `HEAD` now differs so `git cl upload` can be run when ready.

4. **Verify Branch Hierarchy**:
   Runs `git map-branches` and prints the full before/after table of `branch.<branch>.*` config keys.

## Command Line Options

- `UPSTREAM` / `-u, --upstream <BRANCH>`: Upstream to rebase onto: a local branch or a
  remote-tracking branch (`origin/main`, `origin/lkgr`). Default: `origin/main` in gclient
  checkouts, else `main`.
- `-b, --branch <BRANCH>`: Local branch to rebase (defaults to current checked-out branch; automatically checks out `<BRANCH>` if on another branch).
- `-C, --repo <PATH>`: Path to Git repository or worktree (default: `.`).
- `--old-base <COMMIT>`: Explicit old base commit for `git rebase --onto <upstream> <old-base> <branch>` (defaults to `branch.<branch>.base` if valid, an ancestor of `<branch>`, and not already on `<upstream>`).
- `--no-onto`: Run plain `git rebase <upstream>` without using `branch.<branch>.base` as `--onto`.
- `--update-config-only`: Only update `.git/config` tracking and Gerrit metadata without running `git rebase`.
- `--offline`: Skip querying Gerrit REST API for patchset/revision hashes.
- `--dry-run`: Preview planned rebase and `.git/config` changes without mutating git refs or config.

## Tests

```bash
cd ~/github/spuddybuddy/dotfiles/agents/skills/local-branch-rebase && python3 -m unittest local_branch_rebase_test
```
