---
name: feature-cleanup
description: >-
  Audits a Chromium feature file (.h/.cc) to research every base::Feature's
  default state, git history, bugs, about:flags metadata, and active Finch
  studies, determines removal eligibility, outputs JSON and Markdown reports,
  and removes user-approved features into WIP CLs. Use when asked to audit a
  Chromium features file for expired or removable base::Feature flags, generate
  a feature cleanup report, or clean up approved features from a report.
---

# Chromium Feature Cleanup Auditor

Given a Chromium feature file (`.h` and `.cc`), research every `base::Feature`
declared or defined in it, determine whether each feature is eligible for
removal, and produce structured JSON and Markdown reports.

## Preparation & Indexing (Run Once Up Front)

To avoid repeated slow repo scans per feature, run the bundled helper script
[audit_features.py](file:///usr/local/google/home/mfoltz/github/spuddybuddy/dotfiles/agents/skills/feature-cleanup/scripts/audit_features.py)
first (saving output outside the repo, e.g., in the conversation scratch
directory or `/tmp`):

```bash
python3 /usr/local/google/home/mfoltz/github/spuddybuddy/dotfiles/agents/skills/feature-cleanup/scripts/audit_features.py \
  --repo /path/to/chromium/src \
  --paths media/audio/audio_features.cc \
  --out /tmp/features_raw.json
```

For multi-file directory audits, pass a directory to `--paths` and optional
`--exclude` files (plus `--ignore-rev <hash>` for any extra refactoring commits):

```bash
python3 /usr/local/google/home/mfoltz/github/spuddybuddy/dotfiles/agents/skills/feature-cleanup/scripts/audit_features.py \
  --repo /path/to/chromium/src \
  --paths media/ \
  --exclude media/base/media_switches.cc \
  --out /tmp/media_features_raw.json
```

`audit_features.py` automatically builds these local indexes in parallel:
1. **`git blame` & commit index**: Runs `git blame --porcelain` with
   `--ignore-rev e35d3a9 --ignore-rev d121471 --ignore-rev 7440118889a85 --ignore-rev 6697c1149dd72 --ignore-rev a54c03305b51c`,
   deduplicates `#if`/`#else` `BASE_FEATURE` definitions in the same file into a
   single `partially_enabled` entry, and resolves commit CLs, dates, authors,
   and bug IDs via `git show`.
2. **`about:flags` metadata index**: Parses `chrome/browser/flag-metadata.json`
   and cross-references `chrome/browser/about_flags.cc` by feature ID.
3. **Runtime field-trial & testing config index**: Checks
   `chrome/browser/chrome_browser_field_trials.cc` and
   `testing/variations/fieldtrial_testing_config.json`.
4. **Documentation index**: Runs a single `git grep -w -F` over all tracked
   Markdown files (`*.md`, e.g. `docs/`, `README.md`) for each feature's string
   name, C++ identifier, and `about:flags` name(s), recording hits as
   `doc_references` (`path:line`).

Then build the server-side **Finch study index** in one Code Search query across
`google3/googledata/googleclient/chrome/finch/gcl_studies` for all extracted
feature names.

## Audit Workflow

### 1. Enumerate Features
Find all `base::Feature` declarations (`BASE_DECLARE_FEATURE`) and definitions
(`BASE_FEATURE`) in the target `.h` and `.cc` files.

### 2. Determine Default Status
For each `base::Feature`, classify its default state:
* **Enabled everywhere**: `base::FEATURE_ENABLED_BY_DEFAULT` on all platforms
  where the feature is defined (including platform-specific features guarded by
  `#if BUILDFLAG(...)` that only exist on one OS/platform).
* **Disabled everywhere**: `base::FEATURE_DISABLED_BY_DEFAULT` on all platforms
  where the feature is defined (including platform-specific features guarded by
  `#if BUILDFLAG(...)` that only exist on one OS/platform).
* **Partially enabled**: Explicitly enabled for some platforms/buildflags and
  disabled for others (mixed default states), **or** has a uniform `BASE_FEATURE`
  default that is overridden for specific platforms/form factors at runtime
  (e.g., via `chrome/browser/chrome_browser_field_trials.cc`). Record the exact
  conditions or override location.

### 3. Research Git History
Using the `git blame` index (and targeted `git log -L` if a line's latest blame
is a refactoring), identify:
* The **CL that added** the feature.
* The **last CL that modified** the feature's state or definition.

Ignore known bulk refactoring commits:
* `e35d3a9`
* `d121471`
* `7440118889a85` (2-param `BASE_FEATURE` macro migration)
* `6697c1149dd72` (`BASE_FEATURE` helper macro migration in `//media`)
* `a54c03305b51c` (`misc: Migrate BASE_FEATURE macros to 2-argument version`)

### 4. Identify Owners and Bugs
From the adding and modifying CLs (and linked Buganizer/Chromium issues):
* Extract the CL author(s), Chromium issue number(s), and bug owner(s).
* Prefer `@chromium.org` email addresses when available.

### 5. Check `chrome://flags`
Look up the feature in the `about:flags` index to record:
* Associated flag name(s) in `chrome/browser/about_flags.cc`.
* Flag owners and `expiry_milestone` from `chrome/browser/flag-metadata.json`.

### 6. Check Active Finch Studies
Look up the feature name in the Finch index (`google3/googledata/googleclient/chrome/finch/gcl_studies`).
Check whether any matching study is still active (not moved to `launched/` or
past its `max_version`/`end_date`).

### 7. Determine Eligibility (`keep` vs. `remove`)

**Eligible for removal (`remove`)** if any of the following apply and no
exception holds:
* **Enabled everywhere** for **more than 6 months**.
* **Disabled everywhere** for **more than 12 months**.
* Associated bug(s) or CL(s) mention a **specific removal date** that has passed.

**Exceptions (must `keep`)**:
* **Partially enabled**: Enabled for some platforms/conditions and disabled for
  others (mixed default states, including `#if`/`#else` duplicate `BASE_FEATURE`
  definitions or runtime platform/form-factor overrides such as
  `chrome/browser/chrome_browser_field_trials.cc`). Note the controlling
  conditions and do not remove it. *(Platform-specific features that only exist
  under `#if BUILDFLAG(...)` with a single uniform default state and no runtime
  override are **not** partially enabled and remain eligible for removal.)*
* **Active `about:flags` entry**: Any feature with an active (unexpired)
  `chrome://flags` entry (`expiry_milestone` in the future or `-1` / never
  expires) must not be removed.
* **Active Finch experiment**: Any active study in
  `google3/googledata/googleclient/chrome/finch/gcl_studies` uses the feature.
* **Explicit keep reason**: The latest CL or bug update states a specific reason
  to keep the feature.

### 8. Generate Reports (JSON and Markdown)

Use the bundled report generator
[generate_report.py](file:///usr/local/google/home/mfoltz/github/spuddybuddy/dotfiles/agents/skills/feature-cleanup/scripts/generate_report.py)
to evaluate eligibility rules and emit both the JSON and Markdown reports:

```bash
python3 /usr/local/google/home/mfoltz/github/spuddybuddy/dotfiles/agents/skills/feature-cleanup/scripts/generate_report.py \
  --raw-json /tmp/features_raw.json \
  --repo /path/to/chromium/src \
  --bugs-json /tmp/bugs.json \
  --finch-json /tmp/finch.json \
  --current-milestone 160 \
  --title "Feature Cleanup Audit" \
  --out-json /tmp/report.json \
  --out-md /tmp/report.md
```

Produce **both**:
1. A **JSON report** (machine-readable array of feature objects).
2. A **Markdown report** formatted cleanly for HTML conversion, with clickable
   links to CLs (`https://crrev.com/c/<id>`), bugs (`https://crbug.com/<id>`),
   source definitions, and Finch GCLs.

Each feature entry must include:

| Field | Description |
| :--- | :--- |
| `feature_id` | C++ identifier (e.g., `kMyFeature`) |
| `feature_name` | String feature name (e.g., `MyFeature`) |
| `status` | `enabled`, `disabled`, or `partially_enabled` (with conditions) |
| `cls` | Adding and last-modifying CLs (number, link, date, author) |
| `bugs` | Related Chromium issue IDs / links |
| `about_flags` | Associated `chrome://flags` name(s), owners, and `expiry_milestone` |
| `finch_studies` | Active Finch studies referencing the feature (if any) |
| `doc_references` | Checked-in Markdown docs mentioning the feature or its flag (`path:line`) |
| `owners` | Consolidated owners from bugs, CLs, and `about:flags` (prefer `@chromium.org`) |
| `verdict` | `keep` or `remove` |
| `rationale` | Short explanation citing the rule or exception applied |

#### JSON Schema Example
```json
[
  {
    "feature_id": "kExampleFeature",
    "feature_name": "ExampleFeature",
    "status": "enabled",
    "conditions": null,
    "cls": [
      {
        "role": "added",
        "cl": "1234567",
        "url": "https://crrev.com/c/1234567",
        "date": "2025-01-15",
        "author": "dev@chromium.org"
      }
    ],
    "bugs": ["40123456"],
    "about_flags": [
      {
        "name": "example-feature",
        "expiry_milestone": 150,
        "owners": ["dev@chromium.org"]
      }
    ],
    "finch_studies": [],
    "owners": ["dev@chromium.org"],
    "verdict": "remove",
    "rationale": "Default-enabled everywhere since 2025-01-15 (>6 months) with no active Finch studies."
  }
]
```

## Removing Features

After the user has reviewed and approved the feature cleanup report, present a
multiple-choice menu (multi-select, grouped in batches of **five** features) of
the `remove`-verdict features so the user can choose which ones to remove.

For each approved feature, in the current Rift workspace:

1. **Start a new local branch** tracking `origin/main` (e.g.,
   `git checkout -b cleanup-<feature-name> origin/main`).
2. **Remove the feature** following Chromium's built-in
   `//agents/skills/feature-flag-removal/SKILL.md` checklist (inline default
   state, remove dead code/tests/`about:flags`/`fieldtrial_testing_config.json`,
   format with `git cl format`), and **verify that affected tests pass**.
   * **Update documentation**: Remove or rewrite every mention of the feature
     (string name, `k` identifier, `--enable-features=`/`--disable-features=`
     usage, or `chrome://flags` name) in checked-in Markdown files. Start from
     the report's `doc_references`, then re-check before committing with
     `git grep -n -w -e <FeatureName> -e k<FeatureName> [-e <flag-name>] -- '*.md'`.
     If a doc describes behavior that is now always on (or always off), update
     the prose rather than just deleting the flag line.
3. **Commit with the standard CL format**:
   * **Title:** `[media feature cleanup]: Remove obsolete feature <feature name>`
   * **Body:** Include the rationale from the audit report explaining why the
     feature is being removed.
   * **Footers:**
     * `Fixed: <last_bug_id>` (the last bug to touch the feature, if any)
     * `Bug: 40946254`
4. **Select reviewers and CCs**:
   * **Reviewers (`-r`):** Assign the last owner(s) who updated the feature
     code and/or updated the relevant bug. Add additional reviewers if needed
     to satisfy `OWNERS` requirements.
   * **CC (`--cc`):** CC the other individuals identified in the feature report.
5. **Upload as WIP (do not mail for review)**:
   * Upload with `git cl upload` (setting `-r` and `--cc`, without mailing /
     `--send-mail` so the CL remains `[WIP]` until the user sends it for
     review).
