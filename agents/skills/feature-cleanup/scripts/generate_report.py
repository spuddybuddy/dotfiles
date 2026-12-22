#!/usr/bin/env python3
"""Evaluate feature cleanup eligibility and generate JSON + Markdown reports.

Usage:
  python3 generate_report.py \
    --raw-json /tmp/features_raw.json \
    --repo /path/to/chromium/src \
    --current-milestone 160 \
    --out-json /tmp/report.json \
    --out-md /tmp/report.md
"""

import argparse
from datetime import date
import json
import os
import re


def subtract_months(d: date, months: int) -> date:
  year = d.year
  month = d.month - months
  while month <= 0:
    month += 12
    year -= 1
  day = min(d.day, 28)
  return date(year, month, day)


def load_bug_map(path: str | None) -> dict:
  if not path or not os.path.exists(path):
    return {}
  with open(path, encoding="utf-8") as f:
    raw = json.load(f)
  # Support either direct {bug_id: {status, assignee, title}} or Buganizer MCP {"result": "..."}
  if isinstance(raw, dict) and "result" in raw and isinstance(raw["result"], str):
    bug_map = {}
    for block in raw["result"].split("\n---\n"):
      m_id = re.search(r"Issue ID:\s*(\d+)", block)
      if not m_id:
        continue
      bid = m_id.group(1)

      def grab(pat):
        m = re.search(pat, block)
        return m.group(1).strip() if m else None

      bug_map[bid] = {
          "status": grab(r"Status:\s*(.+)"),
          "assignee": grab(r"Assignee:\s*(.+)"),
          "title": grab(r"Title:\s*(.+)"),
      }
    return bug_map
  return raw if isinstance(raw, dict) else {}


def load_finch_map(path: str | None) -> dict:
  if not path or not os.path.exists(path):
    return {}
  with open(path, encoding="utf-8") as f:
    raw = json.load(f)
  return raw if isinstance(raw, dict) else {}


def has_active_about_flag(about_flags: list, current_milestone: int | None) -> list:
  active = []
  for af in about_flags:
    ms = af.get("expiry_milestone")
    if ms is None:
      continue
    if ms == -1 or (current_milestone is not None and ms > current_milestone):
      active.append(af)
  return active


def main():
  parser = argparse.ArgumentParser(
      description="Generate JSON and Markdown feature cleanup reports."
  )
  parser.add_argument("--raw-json", required=True, help="Input JSON from audit_features.py.")
  parser.add_argument("--repo", default=".", help="Path to Chromium src/ checkout.")
  parser.add_argument("--bugs-json", help="Optional Buganizer JSON or MCP output file.")
  parser.add_argument("--finch-json", help="Optional JSON mapping feature_name -> list of active Finch studies.")
  parser.add_argument(
      "--current-milestone",
      type=int,
      default=None,
      help="Current Chromium milestone (about:flags with expiry_milestone > this or -1 are kept).",
  )
  parser.add_argument(
      "--audit-date",
      default=date.today().isoformat(),
      help="Audit date in YYYY-MM-DD format (defaults to today).",
  )
  parser.add_argument("--title", default="Feature Cleanup Audit", help="Markdown report title.")
  parser.add_argument("--scope", default="", help="Optional scope description for Markdown header.")
  parser.add_argument("--out-json", required=True, help="Output JSON report path.")
  parser.add_argument("--out-md", required=True, help="Output Markdown report path.")
  args = parser.parse_args()

  repo = os.path.abspath(args.repo)
  audit_dt = date.fromisoformat(args.audit_date)
  enabled_cutoff = subtract_months(audit_dt, 6).isoformat()
  disabled_cutoff = subtract_months(audit_dt, 12).isoformat()

  with open(args.raw_json, encoding="utf-8") as f:
    raw = json.load(f)

  # Deduplicate (file, feature_id) in case raw JSON wasn't already merged.
  merged = {}
  order = []
  for d in raw:
    key = (d["file"], d["feature_id"])
    if key not in merged:
      merged[key] = d
      order.append(key)
    else:
      prev = merged[key]
      if prev["status"] != d["status"]:
        prev["status"] = "partially_enabled"
      prev["end_line"] = max(prev["end_line"], d["end_line"])
      seen_c = {c["commit"] for c in prev["commits"]}
      for c in d["commits"]:
        if c["commit"] not in seen_c:
          prev["commits"].append(c)
          seen_c.add(c["commit"])
      prev["bugs"] = sorted(set(prev["bugs"]) | set(d["bugs"]))
  data = [merged[k] for k in order]

  bug_map = load_bug_map(args.bugs_json)
  finch_map = load_finch_map(args.finch_json)

  results = []
  for d in data:
    dates = sorted([c["date"] for c in d["commits"] if c.get("date")])
    latest_date = dates[-1] if dates else "unknown"
    status = d["status"]
    finch = finch_map.get(d["feature_name"], [])
    if isinstance(finch, str):
      finch = [finch]

    conditions = None
    if status == "partially_enabled":
      conditions = "Mixed default states across platform/buildflag conditions in source."
    if d.get("in_chrome_browser_field_trials") and status != "partially_enabled":
      status = "partially_enabled"
      conditions = "Runtime override in chrome/browser/chrome_browser_field_trials.cc."

    active_flags = has_active_about_flag(d.get("about_flags", []), args.current_milestone)

    verdict = "keep"
    if status == "partially_enabled":
      rationale = f"Partially enabled: {conditions}"
    elif finch:
      rationale = f"Active Finch study: {'; '.join(finch)}."
    elif active_flags:
      flag_desc = ", ".join(
          f"`{a['name']}` ({'never expires' if a.get('expiry_milestone') == -1 else 'M' + str(a.get('expiry_milestone'))})"
          for a in active_flags
      )
      rationale = f"Active `about:flags` entry: {flag_desc}."
    elif status == "enabled" and latest_date < enabled_cutoff:
      verdict = "remove"
      rationale = f"Default-enabled since {latest_date} (>6 mo), no active Finch study or `about:flags`."
    elif status == "disabled" and latest_date < disabled_cutoff:
      verdict = "remove"
      rationale = f"Default-disabled since {latest_date} (>12 mo), no active Finch study or `about:flags`."
    elif status == "enabled":
      rationale = f"Default-enabled since {latest_date} (<6 mo)."
    elif status == "disabled":
      rationale = f"Default-disabled since {latest_date} (<12 mo)."
    else:
      rationale = f"Unknown default status ({status})."

    if verdict == "remove":
      notes = []
      if d.get("in_fieldtrial_testing_config"):
        notes.append("still in `fieldtrial_testing_config.json`")
      if d.get("doc_references"):
        notes.append(
            "referenced in docs (" + ", ".join(f"`{r}`" for r in d["doc_references"]) + ")"
        )
      open_bugs = [
          b
          for b in d.get("bugs", [])
          if b in bug_map and bug_map[b].get("status") in ("NEW", "ASSIGNED", "ACCEPTED")
      ]
      if open_bugs:
        notes.append("open bug(s): " + ", ".join(open_bugs))
      if notes:
        rationale += " Note: " + "; ".join(notes) + "."

    owners = []

    def add_owner(email):
      if email and email != "N/A" and email not in owners:
        owners.append(email)

    for c in d.get("commits", []):
      add_owner(c.get("author_email"))
    for b in d.get("bugs", []):
      if b in bug_map:
        add_owner(bug_map[b].get("assignee"))
    for af in d.get("about_flags", []):
      for o in af.get("owners", []):
        add_owner(o)
    owners.sort(key=lambda e: (0 if e.endswith("@chromium.org") else 1, e))

    cls_out = [
        {
            "cl": c.get("cl"),
            "url": f"https://crrev.com/c/{c['cl']}" if c.get("cl") else None,
            "date": c.get("date"),
            "author": c.get("author_email"),
            "subject": c.get("subject"),
        }
        for c in d.get("commits", [])
    ]

    results.append({
        "file": d["file"],
        "line": d["start_line"],
        "feature_id": d["feature_id"],
        "feature_name": d["feature_name"],
        "status": status,
        "conditions": conditions,
        "latest_date": latest_date,
        "cls": cls_out,
        "bugs": d.get("bugs", []),
        "about_flags": [
            {
                "name": af["name"],
                "expiry_milestone": af.get("expiry_milestone"),
                "owners": af.get("owners", []),
            }
            for af in d.get("about_flags", [])
        ],
        "finch_studies": finch,
        "in_fieldtrial_testing_config": d.get("in_fieldtrial_testing_config", False),
        "doc_references": d.get("doc_references", []),
        "owners": owners,
        "verdict": verdict,
        "rationale": rationale,
    })

  with open(args.out_json, "w", encoding="utf-8") as f:
    json.dump(results, f, indent=2)

  removes = [r for r in results if r["verdict"] == "remove"]
  keeps = [r for r in results if r["verdict"] == "keep"]
  files_count = len({r["file"] for r in results})

  def fmt_row(r):
    file_link = f"[{os.path.basename(r['file'])}:{r['line']}](file://{repo}/{r['file']}#L{r['line']})"
    cl_links = (
        "<br>".join(
            f"[{c['cl']}]({c['url']}) ({c['date']})" if c["cl"] else f"({c['date']})"
            for c in r["cls"]
        )
        or "None"
    )
    bug_links = (
        ", ".join(
            f"[{b}](https://crbug.com/{b})"
            + (f" ({bug_map[b]['status']})" if b in bug_map and bug_map[b].get("status") else "")
            for b in r["bugs"]
        )
        or "None"
    )
    flags = (
        ", ".join(
            f"`{a['name']}` ({'never' if a.get('expiry_milestone') == -1 else 'M' + str(a.get('expiry_milestone'))})"
            for a in r["about_flags"]
        )
        or "None"
    )
    owners_str = ", ".join(f"`{o}`" for o in r["owners"][:3]) or "Unknown"
    return (
        f"| `{r['feature_id']}` | `{r['feature_name']}` | {file_link} |"
        f" `{r['status']}` | {cl_links} | {bug_links} | {flags} | {owners_str} |"
        f" **{r['verdict']}** — {r['rationale']} |"
    )

  md = [
      f"# {args.title}",
      "",
      f"**Audit Date:** {args.audit_date}  ",
  ]
  if args.scope:
    md.append(f"**Scope:** {args.scope}  ")
  md.extend([
      f"**JSON Report:** [{os.path.basename(args.out_json)}](file://{os.path.abspath(args.out_json)})",
      "",
      "## Summary",
      "",
      f"* **Total features audited:** {len(results)} (across {files_count} file(s))",
      f"* **Eligible for removal (`remove`):** {len(removes)}",
      f"* **Keep (`keep`):** {len(keeps)}",
      "",
      f"## Eligible for Removal (`remove` — {len(removes)} features)",
      "",
      "| Feature ID | Feature Name | File | Status | CLs | Bugs | `about:flags` | Owners | Verdict & Rationale |",
      "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
  ])
  for r in removes:
    md.append(fmt_row(r))

  md.extend([
      "",
      f"## Keep (`keep` — {len(keeps)} features)",
      "",
      "| Feature ID | Feature Name | File | Status | CLs | Bugs | `about:flags` | Owners | Verdict & Rationale |",
      "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
  ])
  for r in keeps:
    md.append(fmt_row(r))

  md.extend([
      "",
      "*(Note: Finch GCL lookups were performed with beta analysis tools and have not been verified by a human; please independently verify against the linked GCL files before removing features.)*",
  ])

  with open(args.out_md, "w", encoding="utf-8") as f:
    f.write("\n".join(md) + "\n")
  print(f"Wrote {args.out_json} and {args.out_md} ({len(removes)} remove, {len(keeps)} keep)")


if __name__ == "__main__":
  main()
