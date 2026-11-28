#!/usr/bin/env python3
"""Claude MR review <-> GitLab.

  post_review.py --context          Print earlier review threads (status + author replies) as JSON,
                                    for Claude to read before reviewing.
  post_review.py .claude-review.json
                                    Post the review:
    - HIGH / Critical: inline threads. Not open to pushback: the job exits non-zero while any
      exist, so the pipeline (and the merge) stays blocked until a new push fixes them.
      Earlier critical threads are closed each run and re-raised only if still present.
    - Optimization / Optional: inline threads the author may fix, or reply to and resolve.
      Never re-posted once raised; threads Claude reports as fixed are resolved with a note.
    - A summary comment grouped by category.
    - Approves when there are no critical findings; otherwise withdraws any earlier approval.
    - Fails closed if the review file is missing or invalid.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request

API = os.environ.get("GITLAB_API_URL", "http://gitlab:8929/api/v4").rstrip("/")
TOKEN = os.environ["GITLAB_REVIEW_TOKEN"]
MR = f"/projects/{os.environ['CI_PROJECT_ID']}/merge_requests/{os.environ['CI_MERGE_REQUEST_IID']}"
SHA = os.environ.get("CI_COMMIT_SHORT_SHA", "")
MARK_RE = re.compile(r"<!-- claude-review(?: (\{.*?\}))? -->")

CATEGORIES = {
    "critical": ("🔴", "HIGH / Critical", "Must be fixed before merge — not open to pushback. The pipeline stays red until a push fixes it."),
    "optimization": ("⚡", "Optimization", "Improves performance. Fix it, or reply with your reasoning and resolve the thread."),
    "optional": ("💡", "Optional", "Nice to have. Fix it, or reply and resolve the thread."),
}


def call(method, path, data=None):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(
        API + path,
        data=body,
        method=method,
        headers={"PRIVATE-TOKEN": TOKEN, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode(errors="replace")[:300]


def paged(path):
    items, page = [], 1
    while True:
        sep = "&" if "?" in path else "?"
        status, batch = call("GET", f"{path}{sep}per_page=100&page={page}")
        if status != 200 or not batch:
            return items
        items += batch
        if len(batch) < 100:
            return items
        page += 1


def marker(meta):
    return f"<!-- claude-review {json.dumps(meta, separators=(',', ':'))} -->"


def parse_meta(body):
    m = MARK_RE.search(body or "")
    if not m:
        return None
    try:
        return json.loads(m.group(1)) if m.group(1) else {}
    except json.JSONDecodeError:
        return {}


def whoami():
    status, me = call("GET", "/user")
    if status != 200:
        sys.exit(f"Cannot authenticate with GITLAB_REVIEW_TOKEN: {status} {me}")
    return me


def bot_threads(me):
    """Finding threads this bot opened in earlier reviews (summary comments excluded)."""
    threads = []
    for disc in paged(f"{MR}/discussions"):
        notes = disc.get("notes") or []
        if not notes:
            continue
        first = notes[0]
        meta = parse_meta(first.get("body"))
        if first.get("author", {}).get("id") != me["id"] or not meta or not first.get("resolvable"):
            continue
        threads.append({
            "thread_id": disc["id"],
            "category": meta.get("cat", "critical"),
            "file": meta.get("file"),
            "line": meta.get("line"),
            "title": meta.get("title", ""),
            "resolved": bool(first.get("resolved")),
            "replies": [
                {"author": n.get("author", {}).get("username"), "body": (n.get("body") or "")[:1000]}
                for n in notes[1:]
                if n.get("author", {}).get("id") != me["id"] and not n.get("system")
            ],
        })
    return threads


def location(f):
    if not f.get("file"):
        return ""
    return f" (`{f['file']}`" + (f":{f['line']}" if f.get("line") else "") + ")"


def load_review(path):
    try:
        with open(path) as fh:
            review = json.load(fh)
        assert isinstance(review.get("findings", []), list)
        for f in review.get("findings", []):
            assert f.get("category") in CATEGORIES, f"unknown category {f.get('category')!r}"
        assert isinstance(review.get("addressed_threads", []), list)
        return review
    except Exception as exc:  # noqa: BLE001 - any problem means no usable review
        print(f"Review file unusable: {exc}", file=sys.stderr)
        return None


def anchor_line(f):
    """Line to anchor a finding on, checked against the file in the checked-out MR head.

    Claude's line number is only trusted if that line actually holds the snippet it quoted;
    otherwise the snippet is searched for (nearest match to the reported line wins).
    Returns None when the location can't be confirmed, so the finding is posted unanchored.
    """
    path, line, snippet = f.get("file"), f.get("line"), (f.get("snippet") or "").strip()
    if not path:
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = [ln.rstrip("\n") for ln in fh]
    except OSError:
        return None
    try:
        line = int(line) if line is not None else None
    except (TypeError, ValueError):
        line = None
    if not snippet:
        return line if line and 1 <= line <= len(lines) else None
    if line and 1 <= line <= len(lines) and lines[line - 1].strip() == snippet:
        return line
    hits = [i + 1 for i, ln in enumerate(lines) if ln.strip() == snippet]
    if not hits:
        hits = [i + 1 for i, ln in enumerate(lines) if snippet in ln]
    if not hits:
        return None
    return min(hits, key=lambda h: abs(h - (line or h)))


def post_finding(f, version):
    f["line"] = anchor_line(f)
    icon, label, rule = CATEGORIES[f["category"]]
    meta = {"cat": f["category"], "file": f.get("file"), "line": f.get("line"), "title": f.get("title", "")}
    head = f"{marker(meta)}\n{icon} **{label}: {f.get('title', 'Issue')}**"
    tail = f"\n\n{f.get('body', '')}\n\n<sub>{rule}</sub>"
    if version and f.get("file") and f.get("line"):
        position = {
            "position_type": "text",
            "base_sha": version["base_commit_sha"],
            "start_sha": version["start_commit_sha"],
            "head_sha": version["head_commit_sha"],
            "old_path": f["file"],
            "new_path": f["file"],
            "new_line": int(f["line"]),
        }
        status, _ = call("POST", f"{MR}/discussions", {"body": head + tail, "position": position})
        if status == 201:
            return
    status, resp = call("POST", f"{MR}/discussions", {"body": head + location(f) + tail})
    if status != 201:
        sys.exit(f"Could not post finding: {status} {resp}")


def post(path):
    review = load_review(path)
    if review is None:
        call("POST", f"{MR}/notes", {"body": f"{marker({})}\n⚠️ **Claude review failed** — no valid review was produced. Check the `claude-review` job log and re-run it."})
        call("POST", f"{MR}/unapprove")
        sys.exit(1)

    me = whoami()
    earlier = bot_threads(me)

    # Critical findings are re-evaluated from scratch every run.
    for t in earlier:
        if t["category"] == "critical" and not t["resolved"]:
            call("PUT", f"{MR}/discussions/{t['thread_id']}", {"resolved": True})

    # Non-critical threads the current code fixes: say so and resolve.
    open_noncritical = {t["thread_id"] for t in earlier if t["category"] != "critical" and not t["resolved"]}
    for tid in review.get("addressed_threads", []):
        if tid in open_noncritical:
            call("POST", f"{MR}/discussions/{tid}/notes", {"body": f"✅ Addressed in {SHA}."})
            call("PUT", f"{MR}/discussions/{tid}", {"resolved": True})

    # Never re-post a non-critical point that was already raised (respects pushback).
    raised = {(t["file"], t["title"].strip().lower()) for t in earlier if t["category"] != "critical"}

    status, versions = call("GET", f"{MR}/versions")
    version = versions[0] if status == 200 and versions else None

    groups = {c: [] for c in CATEGORIES}
    for f in review.get("findings", []):
        if f["category"] != "critical" and (f.get("file"), f.get("title", "").strip().lower()) in raised:
            continue
        post_finding(f, version)
        groups[f["category"]].append(f)

    critical = groups["critical"]
    lines = [
        marker({}),
        "## 🔴 Claude review: changes required" if critical else "## ✅ Claude review: approved",
        "",
        review.get("summary", ""),
        "",
        "| 🔴 HIGH / Critical | ⚡ Optimization | 💡 Optional |",
        "|:-:|:-:|:-:|",
        f"| {len(critical)} | {len(groups['optimization'])} | {len(groups['optional'])} |",
    ]
    for cat, items in groups.items():
        if items:
            icon, label, rule = CATEGORIES[cat]
            lines += ["", f"### {icon} {label}", f"<sub>{rule}</sub>", ""]
            lines += [f"- **{f.get('title', '')}**{location(f)}" for f in items]
    if not any(groups.values()):
        lines += ["", "No new findings."]
    lines += ["", f"<sub>Reviewed commit {SHA}</sub>"]
    call("POST", f"{MR}/notes", {"body": "\n".join(lines)})

    if critical:
        call("POST", f"{MR}/unapprove")
        sys.exit(f"{len(critical)} HIGH / Critical finding(s): fix them and push to unblock this MR.")
    status, resp = call("POST", f"{MR}/approve")
    print("Approved" if status in (200, 201) else f"Approve returned {status}: {resp}")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--context":
        print(json.dumps(bot_threads(whoami()), indent=2))
    else:
        post(sys.argv[1] if len(sys.argv) > 1 else ".claude-review.json")


if __name__ == "__main__":
    main()
