#!/usr/bin/env python3
"""Extract BASE_FEATURE definitions, git blame/history, about:flags, and field trials.

Usage:
  python3 audit_features.py --repo /path/to/chromium/src --paths media/audio/audio_features.cc --out report_raw.json
  python3 audit_features.py --repo /path/to/chromium/src --paths media/ --exclude media/base/media_switches.cc --out report_raw.json
"""

import argparse
import concurrent.futures
import json
import os
import re
import subprocess

DEFAULT_IGNORE_REVS = [
    "e35d3a9",
    "d121471",
    "7440118889a85",
    "6697c1149dd72",
    "a54c03305b51c",
]


def run(repo, cmd):
  return subprocess.check_output(
      cmd, cwd=repo, text=True, stderr=subprocess.DEVNULL
  )


def get_target_files(repo, paths, excludes):
  out = run(repo, ["git", "grep", "-l", "BASE_FEATURE(", "--", *paths])
  exclude_set = set(excludes)
  return sorted(
      f.strip()
      for f in out.splitlines()
      if f.strip() and f.strip() not in exclude_set
  )


def parse_features_in_file(repo, rel_path):
  full = os.path.join(repo, rel_path)
  with open(full, "r", encoding="utf-8", errors="replace") as f:
    lines = f.readlines()

  features = []
  i = 0
  while i < len(lines):
    line = lines[i]
    if "BASE_FEATURE(" in line and not line.lstrip().startswith("//"):
      start_line = i + 1
      block = line
      j = i
      while ");" not in block and j + 1 < len(lines) and j - i < 15:
        j += 1
        block += lines[j]
      end_line = j + 1

      m3 = re.search(
          r'BASE_FEATURE\(\s*([A-Za-z0-9_]+)\s*,\s*"([^"]+)"\s*,', block, re.S
      )
      m2 = re.search(r"BASE_FEATURE\(\s*([A-Za-z0-9_]+)\s*,", block, re.S)
      if m3:
        fid = m3.group(1)
        fname = m3.group(2)
      elif m2:
        fid = m2.group(1)
        fname = (
            fid[1:]
            if fid.startswith("k") and len(fid) > 1 and fid[1].isupper()
            else fid
        )
      else:
        i = j + 1
        continue

      has_enabled = "FEATURE_ENABLED_BY_DEFAULT" in block
      has_disabled = "FEATURE_DISABLED_BY_DEFAULT" in block
      if has_enabled and has_disabled:
        status = "partially_enabled"
      elif has_enabled:
        status = "enabled"
      elif has_disabled:
        status = "disabled"
      else:
        status = "unknown"

      comments = []
      k = i - 1
      while k >= 0 and (
          lines[k].lstrip().startswith("//") or lines[k].strip() == ""
      ):
        if lines[k].lstrip().startswith("//"):
          comments.append(lines[k].strip())
        elif comments:
          break
        k -= 1
      comments.reverse()

      features.append({
          "file": rel_path,
          "start_line": start_line,
          "end_line": end_line,
          "feature_id": fid,
          "feature_name": fname,
          "status": status,
          "block": block.strip(),
          "comments": "\n".join(comments),
      })
      i = j + 1
    else:
      i += 1

  # Merge duplicate feature_id definitions in the same file (e.g. #if/#else BASE_FEATURE).
  merged = {}
  order = []
  for feat in features:
    fid = feat["feature_id"]
    if fid not in merged:
      merged[fid] = feat
      order.append(fid)
    else:
      prev = merged[fid]
      if prev["status"] != feat["status"]:
        prev["status"] = "partially_enabled"
      prev["end_line"] = max(prev["end_line"], feat["end_line"])
      prev["block"] += "\n" + feat["block"]
      if feat["comments"] and feat["comments"] not in prev["comments"]:
        prev["comments"] = (prev["comments"] + "\n" + feat["comments"]).strip()
  return [merged[fid] for fid in order]


def blame_file(repo, ignore_revs, rel_path):
  cmd = ["git", "blame", "--porcelain"]
  for rev in ignore_revs:
    cmd.extend(["--ignore-rev", rev])
  cmd.append(rel_path)
  out = run(repo, cmd)
  line_to_commit = {}
  for line in out.splitlines():
    m = re.match(r"^([0-9a-f]{40}) \d+ (\d+)", line)
    if m:
      line_to_commit[int(m.group(2))] = m.group(1)
  return rel_path, line_to_commit


def get_commit_info(repo, commit):
  fmt = "%H%n%ai%n%an%n%ae%n%B"
  out = run(repo, ["git", "show", "--no-patch", f"--format={fmt}", commit])
  parts = out.split("\n", 4)
  body = parts[4] if len(parts) > 4 else ""
  cl_m = re.search(
      r"Reviewed-on:\s*https://chromium-review\.googlesource\.com/c/chromium/src/\+/(\d+)",
      body,
  )
  bugs = set()
  for m in re.finditer(r"(?:Bug|Fixed|Fixes):\s*([^\n]+)", body, re.I):
    for num in re.findall(r"\b(\d{6,10})\b", m.group(1)):
      bugs.add(num)
  for num in re.findall(r"(?:crbug\.com/|b/)(\d{6,10})", body):
    bugs.add(num)
  return {
      "commit": parts[0][:13],
      "date": parts[1][:10],
      "author_name": parts[2],
      "author_email": parts[3],
      "cl": cl_m.group(1) if cl_m else None,
      "subject": body.splitlines()[0] if body.splitlines() else "",
      "bugs": sorted(bugs),
  }


def find_doc_references(repo, features):
  """Find references to features in checked-in Markdown documentation.

  Runs a single `git grep` over all tracked `*.md` files for every feature's
  string name, C++ identifier, and associated `about:flags` names, and returns
  {feature_id: ["path:line", ...]}.
  """
  terms = {}
  for feat in features:
    names = {feat["feature_name"], feat["feature_id"]}
    names.update(af["name"] for af in feat.get("about_flags", []))
    for n in names:
      if n:
        terms.setdefault(n, set()).add(feat["feature_id"])
  if not terms:
    return {}
  cmd = ["git", "grep", "-n", "-I", "-F", "-w"]
  for t in sorted(terms):
    cmd += ["-e", t]
  cmd += ["--", "*.md"]
  try:
    out = run(repo, cmd)
  except subprocess.CalledProcessError:
    return {}  # No matches.
  refs = {}
  for line in out.splitlines():
    parts = line.split(":", 2)
    if len(parts) < 3:
      continue
    path, lineno, text = parts
    for t, fids in terms.items():
      if re.search(r"(?<![\w-])" + re.escape(t) + r"(?![\w-])", text):
        for fid in fids:
          loc = f"{path}:{lineno}"
          if loc not in refs.setdefault(fid, []):
            refs[fid].append(loc)
  return refs


def main():
  parser = argparse.ArgumentParser(
      description="Audit Chromium BASE_FEATURE definitions and metadata."
  )
  parser.add_argument(
      "--repo", default=".", help="Path to Chromium src/ checkout."
  )
  parser.add_argument(
      "--paths",
      nargs="+",
      required=True,
      help="File(s) or directory(ies) relative to --repo to scan.",
  )
  parser.add_argument(
      "--exclude",
      nargs="*",
      default=[],
      help="Relative file paths to exclude from scanning.",
  )
  parser.add_argument(
      "--ignore-rev",
      action="append",
      default=[],
      help="Additional git commit hashes to ignore in git blame.",
  )
  parser.add_argument(
      "--workers", type=int, default=8, help="Parallel git blame workers."
  )
  parser.add_argument(
      "--out", required=True, help="Output JSON file path."
  )
  args = parser.parse_args()

  repo = os.path.abspath(args.repo)
  ignore_revs = DEFAULT_IGNORE_REVS + args.ignore_rev
  files = get_target_files(repo, args.paths, args.exclude)

  all_features = []
  for f in files:
    all_features.extend(parse_features_in_file(repo, f))

  blame_map = {}
  with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
    futures = [ex.submit(blame_file, repo, ignore_revs, f) for f in files]
    for fut in concurrent.futures.as_completed(futures):
      rel_path, line_map = fut.result()
      blame_map[rel_path] = line_map

  commits = set()
  for feat in all_features:
    lm = blame_map[feat["file"]]
    feat_commits = []
    for ln in range(feat["start_line"], feat["end_line"] + 1):
      c = lm.get(ln)
      if c and c not in feat_commits:
        feat_commits.append(c)
        commits.add(c)
    feat["blame_commits"] = feat_commits

  commit_info = {c: get_commit_info(repo, c) for c in sorted(commits)}

  with open(
      os.path.join(repo, "chrome/browser/about_flags.cc"),
      encoding="utf-8",
      errors="replace",
  ) as f:
    about_flags_text = f.read()
  with open(
      os.path.join(repo, "chrome/browser/flag-metadata.json"),
      encoding="utf-8",
      errors="replace",
  ) as f:
    meta_lines = [l for l in f if not l.lstrip().startswith("//")]
    flag_meta = {
        e["name"]: e for e in json.loads("".join(meta_lines)) if "name" in e
    }
  with open(
      os.path.join(repo, "chrome/browser/chrome_browser_field_trials.cc"),
      encoding="utf-8",
      errors="replace",
  ) as f:
    field_trials_text = f.read()
  with open(
      os.path.join(repo, "testing/variations/fieldtrial_testing_config.json"),
      encoding="utf-8",
      errors="replace",
  ) as f:
    ft_config_text = f.read()

  for feat in all_features:
    fid = feat["feature_id"]
    fname = feat["feature_name"]
    feat["commits"] = [commit_info[c] for c in feat["blame_commits"]]
    comment_bugs = set(
        re.findall(r"(?:crbug\.com/|b/)(\d{6,10})", feat["comments"])
    )
    all_bugs = set(comment_bugs)
    for ci in feat["commits"]:
      all_bugs.update(ci["bugs"])
    feat["bugs"] = sorted(all_bugs)

    about_hits = []
    for m in re.finditer(
        r'\{\s*"([a-z0-9-]+)"[^}]*?\b' + re.escape(fid) + r"\b",
        about_flags_text,
        re.S,
    ):
      flag_name = m.group(1)
      if len(m.group(0)) < 500:
        about_hits.append(flag_meta.get(flag_name, {"name": flag_name}))
    feat["about_flags"] = about_hits
    feat["in_chrome_browser_field_trials"] = fid in field_trials_text
    feat["in_fieldtrial_testing_config"] = f'"{fname}"' in ft_config_text
    del feat["blame_commits"]

  doc_refs = find_doc_references(repo, all_features)
  for feat in all_features:
    feat["doc_references"] = doc_refs.get(feat["feature_id"], [])

  with open(args.out, "w", encoding="utf-8") as f:
    json.dump(all_features, f, indent=2)
  print(f"Extracted {len(all_features)} features across {len(files)} files -> {args.out}")


if __name__ == "__main__":
  main()
