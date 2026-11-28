#!/usr/bin/env python3
"""Claude MR review <-> GitLab.

  post_review.py --prepare          Decide the review scope and write Claude's inputs:
                                    .claude-review-diff.patch, .claude-review-threads.json,
                                    .claude-review-scope.json and .claude-review-scope.md.
                                    Prints "review" or "skip".
    - Skip: the MR touches only docs, images, lockfiles or generated files, or a follow-up push
      changed nothing but those (CLAUDE.md always counts as code).
    - Lockfiles and generated files are never put in the diff (extend with REVIEW_EXCLUDE).
    - Model: REVIEW_MODEL_SMALL (default sonnet) up to REVIEW_SMALL_DIFF_LINES changed lines
      (default 400), else REVIEW_MODEL_LARGE (default opus); REVIEW_MODEL forces one model.
      Written to .claude-review-model.
    - Turn cap: REVIEW_MAX_TURNS (default 15) for small diffs, REVIEW_MAX_TURNS_LARGE (default 25)
      above the threshold. Written to .claude-review-turns.
    - Full review: the first review, a re-run on an already reviewed commit, or when the last
      reviewed commit is no longer in the branch's history (rebase, force push).
    - Follow-up review: only what changed in the MR's files since the last reviewed commit,
      plus the whole MR diff of every file behind an open critical thread, so those get
      re-checked. Any open critical thread without a file forces a full review.
  post_review.py --unchanged        Used after "skip": posts a short note, resolves critical threads
                                    on code the MR no longer changes, and approves.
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

import fnmatch
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

API = os.environ.get("GITLAB_API_URL", "http://gitlab:8929/api/v4").rstrip("/")
TOKEN = os.environ["GITLAB_REVIEW_TOKEN"]
MR = f"/projects/{os.environ['CI_PROJECT_ID']}/merge_requests/{os.environ['CI_MERGE_REQUEST_IID']}"
SHA = os.environ.get("CI_COMMIT_SHORT_SHA", "")
FULL_SHA = os.environ.get("CI_COMMIT_SHA", "")
SCOPE_FILE = ".claude-review-scope.json"

# Never shown to Claude: lockfiles and generated files. Extra patterns, comma-separated, can be
# added per project with the REVIEW_EXCLUDE CI variable (e.g. "*.generated.ts,fixtures/").
# Patterns without "/" match the file name; "dir/" matches a directory anywhere in the path;
# anything else matches the whole path.
NOISE = [
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb",
    "poetry.lock", "Pipfile.lock", "uv.lock", "pdm.lock", "Cargo.lock", "go.sum",
    "composer.lock", "Gemfile.lock", "packages.lock.json", "flake.lock",
    "*.min.js", "*.min.css", "*.map", "*_pb2.py", "*_pb2_grpc.py", "*.pb.go", "*.snap",
    "dist/", "build/", "node_modules/", "vendor/", "__snapshots__/",
]
# Reviewed alongside code, but an MR (or a follow-up push) touching only these isn't reviewed.
NON_CODE = [
    "*.md", "*.rst", "*.adoc", "docs/", "LICENSE", "LICENSE.*", "NOTICE", "AUTHORS", "CHANGELOG*",
    "*.png", "*.jpg", "*.jpeg", "*.gif", "*.svg", "*.ico", "*.webp",
]
ALWAYS_CODE = ["CLAUDE.md"]  # the rules the reviewer enforces: changes to them get reviewed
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


def git(*args):
    res = subprocess.run(["git", *args], capture_output=True, text=True)
    return res.returncode, res.stdout


def git_files(*args):
    code, out = git("diff", "--name-only", *args)
    return [f for f in out.splitlines() if f] if code == 0 else []


def matches(path, patterns):
    name = path.rsplit("/", 1)[-1]
    for pat in patterns:
        if pat.endswith("/"):
            if f"/{pat}" in f"/{path}":
                return True
        elif "/" in pat:
            if fnmatch.fnmatchcase(path, pat):
                return True
        elif fnmatch.fnmatchcase(name, pat):
            return True
    return False


def noise_patterns():
    extra = [p.strip() for p in os.environ.get("REVIEW_EXCLUDE", "").split(",") if p.strip()]
    return NOISE + extra


def is_code(path):
    return matches(path, ALWAYS_CODE) or not matches(path, NON_CODE)


def last_reviewed_sha(me):
    """Commit of this bot's most recent completed review, read from its summary comment."""
    notes = paged(f"{MR}/notes?sort=desc&order_by=created_at")
    for n in sorted(notes, key=lambda n: n.get("created_at") or "", reverse=True):
        meta = parse_meta(n.get("body"))
        if n.get("author", {}).get("id") == me["id"] and meta and meta.get("kind") == "summary" and meta.get("sha"):
            return meta["sha"]
    return None


def write(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def choose_scope(me, threads, target, head):
    mr_range = f"origin/{target}...HEAD"
    noise = noise_patterns()
    all_files = git_files(mr_range)
    mr_files = [f for f in all_files if not matches(f, noise)]
    excluded = sorted(set(all_files) - set(mr_files))
    open_crit = [t for t in threads if t["category"] == "critical" and not t["resolved"]]

    if not any(is_code(f) for f in mr_files):
        return {"mode": "trivial", "base": None, "files": all_files, "excluded": excluded}, ""

    last = last_reviewed_sha(me)
    reason = None
    if not last:
        reason = "first review"
    elif last == head:
        reason = "re-run on an already reviewed commit"
    elif git("merge-base", "--is-ancestor", last, "HEAD")[0] != 0:
        reason = "last reviewed commit is no longer in this branch (rebase or force push)"
    elif any(not t["file"] for t in open_crit):
        reason = "an open critical finding isn't tied to a file"
    if reason:
        scope = {"mode": "full", "reason": reason, "base": None, "excluded": excluded}
        return scope, git("diff", mr_range, "--", *mr_files)[1]

    crit_files = sorted({t["file"] for t in open_crit} & set(mr_files))
    changed = sorted((set(git_files(last, "HEAD")) & set(mr_files)) - set(crit_files))
    scope = {"mode": "incremental", "base": last, "changed_files": changed, "critical_files": crit_files,
             "excluded": excluded}
    if not any(is_code(f) for f in changed) and not crit_files:
        return dict(scope, mode="unchanged"), ""
    patch = ""
    if crit_files:
        patch += git("diff", mr_range, "--", *crit_files)[1]
    if changed:
        patch += git("diff", last, "HEAD", "--", *changed)[1]
    return scope, patch


def scope_text(scope):
    note = ""
    if scope.get("excluded"):
        note = ("Left out of the diff as lockfiles or generated files (don't review them): "
                + ", ".join(scope["excluded"]) + ".\n")
    if scope["mode"] == "full":
        return f"Full review ({scope['reason']}): the diff is the whole merge request.\n" + note
    lines = [
        f"Follow-up review. You already reviewed this MR up to commit {scope['base'][:12]}.",
        "The diff holds only what changed since then, in the MR's files: "
        + (", ".join(scope["changed_files"]) or "none") + ".",
    ]
    if scope["critical_files"]:
        lines.append("It also holds the whole MR diff of the files behind open critical threads, so you can "
                     "re-check them: " + ", ".join(scope["critical_files"]) + ".")
    return "\n".join(lines) + "\n" + note


def changed_lines(patch):
    """Added plus removed lines, not counting file headers."""
    return sum(1 for ln in patch.splitlines()
               if ln[:1] in "+-" and not ln.startswith(("+++ ", "--- ")))


def pick_model(size):
    """Smaller model for small diffs. REVIEW_MODEL forces one model for every review."""
    forced = os.environ.get("REVIEW_MODEL", "").strip()
    if forced:
        return forced
    try:
        limit = int(os.environ.get("REVIEW_SMALL_DIFF_LINES", "400"))
    except ValueError:
        limit = 400
    if size <= limit:
        return os.environ.get("REVIEW_MODEL_SMALL", "").strip() or "sonnet"
    return os.environ.get("REVIEW_MODEL_LARGE", "").strip() or "opus"


def pick_turns(size):
    """Turn cap: small diffs need few turns; a cut-off review fails closed, so large ones get more."""
    def num(name, default):
        try:
            return int(os.environ.get(name, default))
        except ValueError:
            return default
    small = size <= num("REVIEW_SMALL_DIFF_LINES", 400)
    return num("REVIEW_MAX_TURNS", 15) if small else num("REVIEW_MAX_TURNS_LARGE", 25)


def prepare():
    me = whoami()
    threads = bot_threads(me)
    write(".claude-review-threads.json", json.dumps(threads, indent=2))
    target = os.environ.get("CI_MERGE_REQUEST_TARGET_BRANCH_NAME", "main")
    head = FULL_SHA or git("rev-parse", "HEAD")[1].strip()
    scope, patch = choose_scope(me, threads, target, head)
    scope["changed_lines"] = changed_lines(patch)
    scope["model"] = pick_model(scope["changed_lines"])
    scope["max_turns"] = pick_turns(scope["changed_lines"])
    write(SCOPE_FILE, json.dumps(scope))
    write(".claude-review-model", scope["model"] + "\n")
    write(".claude-review-turns", f"{scope['max_turns']}\n")
    write(".claude-review-diff.patch", patch)
    skip = scope["mode"] in ("unchanged", "trivial")
    write(".claude-review-scope.md", "" if skip else scope_text(scope))
    if skip:
        print("skip")
    else:
        print("review")
        print(f"{scope['mode']} review, {scope['changed_lines']} changed lines, "
              f"model {scope['model']}, max {scope['max_turns']} turns", file=sys.stderr)


def summary_marker(scope):
    return marker({"kind": "summary", "sha": FULL_SHA, "base": (scope or {}).get("base")})


def read_scope():
    try:
        with open(SCOPE_FILE) as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def unchanged():
    """After a skip: close critical threads the MR no longer touches, note why, approve."""
    me = whoami()
    scope = read_scope() or {}
    trivial = scope.get("mode") == "trivial"
    for t in bot_threads(me):
        if t["category"] == "critical" and not t["resolved"]:
            what = f"changes `{t['file']}`" if t["file"] else "changes any code"
            call("POST", f"{MR}/discussions/{t['thread_id']}/notes",
                 {"body": f"✅ This merge request no longer {what} as of {SHA}."})
            call("PUT", f"{MR}/discussions/{t['thread_id']}", {"resolved": True})
    if trivial:
        title = "## ✅ Claude review: nothing to review"
        text = ("This merge request only changes documentation, lockfiles or generated files, "
                "so Claude didn't review it.")
    else:
        base = (scope.get("base") or "")[:8]
        title = "## ✅ Claude review: no new changes to review"
        text = (f"Nothing in this merge request's code changed since the last review ({base}), "
                "so that review stands.")
    call("POST", f"{MR}/notes", {"body": "\n".join([
        summary_marker(scope), title, "", text, "", f"<sub>Reviewed commit {SHA}</sub>",
    ])})
    status, resp = call("POST", f"{MR}/approve")
    print("Approved" if status in (200, 201) else f"Approve returned {status}: {resp}")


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
    scope = read_scope()
    lines = [
        summary_marker(scope),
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
    model = f" · {scope['changed_lines']} changed lines, {scope['model']}" if scope and scope.get("model") else ""
    if scope and scope.get("mode") == "incremental":
        lines += ["", f"<sub>Reviewed commit {SHA}: changes since {scope['base'][:8]}{model}</sub>"]
    else:
        lines += ["", f"<sub>Reviewed commit {SHA}{model}</sub>"]
    call("POST", f"{MR}/notes", {"body": "\n".join(lines)})

    if critical:
        call("POST", f"{MR}/unapprove")
        sys.exit(f"{len(critical)} HIGH / Critical finding(s): fix them and push to unblock this MR.")
    status, resp = call("POST", f"{MR}/approve")
    print("Approved" if status in (200, 201) else f"Approve returned {status}: {resp}")


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else None
    if arg == "--context":
        print(json.dumps(bot_threads(whoami()), indent=2))
    elif arg == "--prepare":
        prepare()
    elif arg == "--unchanged":
        unchanged()
    else:
        post(sys.argv[1] if len(sys.argv) > 1 else ".claude-review.json")


if __name__ == "__main__":
    main()
