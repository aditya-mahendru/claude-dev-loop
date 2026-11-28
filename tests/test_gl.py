"""Tests for skills/gitlab-kanban/scripts/gl against an in-memory fake GitLab.

Run: python -m pytest tests -q
"""

import importlib.machinery
import importlib.util
import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pytest

GL_PATH = Path(__file__).resolve().parents[1] / "skills/gitlab-kanban/scripts/gl"
loader = importlib.machinery.SourceFileLoader("gl", str(GL_PATH))
spec = importlib.util.spec_from_loader("gl", loader)
gl = importlib.util.module_from_spec(spec)
loader.exec_module(gl)

TOKEN = "test-token-123"
PROJ = "/projects/workspace%2Fdemo"


class FakeGitLab:
    """Just enough of the GitLab v4 API for gl, with state kept in dicts."""

    def __init__(self):
        self.issues = {}
        self.notes = []
        self.mrs = {}
        self.mr_pipelines = {}  # mr iid -> list of pipelines
        self.jobs = {}  # pipeline id -> jobs
        self.traces = {}
        self.discussions = {}  # mr iid -> list
        self.branch_pipelines = []
        self.calls = []
        self.next_pipe = 100

    def add_issue(self, iid, title, labels=(), desc="", state="opened"):
        self.issues[iid] = {"iid": iid, "title": title, "labels": list(labels), "description": desc, "state": state}

    def handle(self, method, path, query, body):
        self.calls.append((method, path, body))
        if path == "/api/v4/user":
            return 200, {"username": "aditya"}
        assert path.startswith("/api/v4" + PROJ), path
        rest = path[len("/api/v4" + PROJ):]
        parts = [p for p in rest.split("/") if p]

        if parts == ["issues"] and method == "GET":
            state = query.get("state", ["opened"])[0]
            items = [i for i in self.issues.values() if state == "all" or i["state"] == state]
            return 200, items
        if parts == ["issues"] and method == "POST":
            iid = max(self.issues, default=0) + 1
            self.add_issue(iid, body["title"], [l for l in body["labels"].split(",") if l], body["description"])
            return 201, self.issues[iid]
        if len(parts) == 2 and parts[0] == "issues":
            it = self.issues[int(parts[1])]
            if method == "PUT":
                # Real GitLab order: add first, then remove.
                labels = it["labels"] + [l for l in body.get("add_labels", "").split(",") if l and l not in it["labels"]]
                remove = [l for l in body.get("remove_labels", "").split(",") if l]
                it["labels"] = [l for l in labels if l not in remove]
                if "description" in body:
                    it["description"] = body["description"]
                if body.get("state_event") == "close":
                    it["state"] = "closed"
            return 200, it
        if len(parts) == 3 and parts[0] == "issues" and parts[2] == "notes":
            self.notes.append((int(parts[1]), body["body"]))
            return 201, {}

        if parts == ["merge_requests"] and method == "GET":
            if "search" in query:
                return 200, [m for m in self.mrs.values() if m["state"] == "opened"]
            br = query.get("source_branch", [None])[0]
            return 200, [m for m in self.mrs.values() if m["source_branch"] == br and m["state"] == "opened"]
        if parts == ["merge_requests"] and method == "POST":
            iid = max(self.mrs, default=0) + 1
            self.mrs[iid] = {"iid": iid, "title": body["title"], "description": body["description"],
                             "source_branch": body["source_branch"], "state": "opened", "sha": "abc123",
                             "web_url": f"http://gl/mr/{iid}", "detailed_merge_status": "ci_still_running"}
            return 201, self.mrs[iid]
        if parts[:1] == ["merge_requests"] and len(parts) >= 2:
            mr = self.mrs[int(parts[1])]
            tail = parts[2:]
            if not tail:
                if method == "PUT":
                    mr.update(body)
                return 200, mr
            if tail == ["pipelines"] and method == "GET":
                return 200, self.mr_pipelines.get(mr["iid"], [])
            if tail == ["pipelines"] and method == "POST":
                self.next_pipe += 1
                pipe = {"id": self.next_pipe, "sha": mr["sha"], "status": "running"}
                self.mr_pipelines.setdefault(mr["iid"], []).insert(0, pipe)
                return 201, pipe
            if tail == ["approvals"]:
                return 200, {"approved_by": [{"user": {"name": "Claude Reviewer"}}]}
            if tail == ["discussions"]:
                return 200, self.discussions.get(mr["iid"], [])
            if tail == ["merge"]:
                mr["state"] = "merged"
                self.merge_body = body
                return 200, {"merge_commit_sha": "deadbeefcafe", "squash_commit_sha": "5a5a5a5a5a"}
            if len(tail) == 3 and tail[0] == "discussions" and tail[2] == "notes":
                d = next(d for d in self.discussions[mr["iid"]] if d["id"] == tail[1])
                d["notes"].append({"body": body["body"], "author": {"username": "aditya"}, "system": False})
                return 201, {}
            if len(tail) == 2 and tail[0] == "discussions" and method == "PUT":
                d = next(d for d in self.discussions[mr["iid"]] if d["id"] == tail[1])
                d["notes"][0]["resolved"] = body["resolved"]
                return 200, d

        if len(parts) == 3 and parts[0] == "pipelines" and parts[2] == "jobs":
            return 200, self.jobs.get(int(parts[1]), [])
        if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "trace":
            return 200, self.traces[int(parts[1])]
        if parts == ["pipelines"]:
            return 200, self.branch_pipelines
        if not parts:
            return 200, {"default_branch": "main"}
        if parts[:2] == ["repository", "branches"]:
            return 200, {"commit": {"id": "mainsha"}}
        return 404, {"message": f"no fake for {method} {path}"}


@pytest.fixture
def fake(monkeypatch):
    state = FakeGitLab()

    class Handler(BaseHTTPRequestHandler):
        def _go(self):
            if self.headers.get("PRIVATE-TOKEN") != TOKEN:
                self._send(401, {"message": "401 Unauthorized"})
                return
            u = urlparse(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if n else {}
            try:
                code, payload = state.handle(self.command, unquote(u.path).replace("workspace/demo", "workspace%2Fdemo"),
                                             parse_qs(u.query), body)
            except (KeyError, StopIteration):
                code, payload = 404, {"message": "404 Not Found"}
            self._send(code, payload)

        def _send(self, code, payload):
            data = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PUT = _go

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GITLAB_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("GITLAB_TOKEN", TOKEN)
    monkeypatch.setenv("GL_PROJECT", "workspace/demo")
    monkeypatch.setattr(gl.time, "sleep", lambda s: None)
    yield state
    server.shutdown()


def run(*args):
    """Run gl and return (exit code, stdout)."""
    import io, contextlib
    buf, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
        try:
            gl.main(list(args))
        except SystemExit as e:
            code = e.code or 0
    return code, buf.getvalue() + err.getvalue()


STORY = "## Goal\nx\n\n## Acceptance criteria\n- [ ] API returns 200\n- [ ] Tests cover the parser\n- [x] Done already\n"


def test_whoami_never_prints_token(fake):
    code, out = run("whoami")
    assert code == 0 and out.startswith("aditya @ http://127.0.0.1")
    assert TOKEN not in out


def test_missing_token(fake, monkeypatch):
    monkeypatch.delenv("GITLAB_TOKEN")
    code, out = run("whoami")
    assert code == 1 and "GITLAB_TOKEN is not set" in out


def test_stories_and_filter(fake):
    fake.add_issue(1, "Login", ["To Do", "feature", "P1"])
    fake.add_issue(2, "Parser", ["Doing", "bug"])
    code, out = run("stories")
    assert "#1" in out and "To Do" in out and "#2" in out
    code, out = run("stories", "--status", "doing")
    assert "#2" in out and "#1" not in out


def test_move_keeps_target_label(fake):
    fake.add_issue(1, "Login", ["To Do", "feature"])
    code, out = run("story", "move", "1", "Doing", "-m", "Plan: do it")
    assert code == 0 and "#1 -> Doing (+comment)" in out
    assert fake.issues[1]["labels"] == ["feature", "Doing"]
    assert fake.notes == [(1, "Plan: do it")]
    put = next(b for m, p, b in fake.calls if m == "PUT")
    assert "Doing" not in put["remove_labels"].split(",")


def test_move_to_open_and_bad_status(fake):
    fake.add_issue(1, "Login", ["Review"])
    assert run("story", "move", "1", "open")[0] == 0
    assert fake.issues[1]["labels"] == []
    code, out = run("story", "move", "1", "Done")
    assert code == 1 and "unknown status" in out


def test_show_lists_unticked_criteria(fake):
    fake.add_issue(3, "Parser", ["Doing"], STORY)
    code, out = run("story", "show", "3")
    assert "criteria 1/3 ticked" in out
    assert "[ ] API returns 200" in out and "Done already" not in out


def test_tick_unique_and_ambiguous(fake):
    fake.add_issue(3, "Parser", ["Doing"], STORY)
    code, out = run("story", "tick", "3", "parser")
    assert code == 0 and "1 criteria left" in out
    assert "- [x] Tests cover the parser" in fake.issues[3]["description"]
    fake.add_issue(4, "Other", [], "- [ ] add a test\n- [ ] add a test fixture\n")
    code, out = run("story", "tick", "4", "add a test")
    assert code == 1 and "2 unticked criteria match" in out


def test_status_and_close(fake):
    fake.add_issue(5, "Thing", ["Review", "chore"])
    assert run("story", "status", "5")[1].strip() == "Review"
    code, out = run("story", "close", "5", "-m", "summary")
    assert code == 0 and fake.issues[5]["state"] == "closed"
    assert fake.issues[5]["labels"] == ["chore"]
    assert run("story", "status", "5")[1].strip() == "Closed"


def test_create_with_status_and_body_file(fake, tmp_path):
    f = tmp_path / "s.md"
    f.write_text(STORY)
    code, out = run("story", "create", "--title", "New", "--labels", "feature,P2,M", "--body", f"@{f}", "--status", "to do")
    assert code == 0 and "#1 created: New" in out
    assert fake.issues[1]["labels"] == ["feature", "P2", "M", "To Do"]
    assert fake.issues[1]["description"] == STORY


@pytest.fixture
def repo(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    sh = lambda *a, cwd=work: subprocess.run(a, cwd=cwd, check=True, capture_output=True)
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    # GitLab accepts push options (-o ci.skip); a local bare repo must be told to.
    subprocess.run(["git", "-C", str(origin), "config", "receive.advertisePushOptions", "true"], check=True)
    work.mkdir()
    sh("git", "init", "-q", "-b", "main")
    sh("git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "init")
    sh("git", "remote", "add", "origin", str(origin))
    sh("git", "push", "-q", "origin", "main")
    sh("git", "switch", "-q", "-c", "7-parser")
    monkeypatch.chdir(work)
    return work


def test_mr_open_draft_starts_one_pipeline(fake, repo):
    fake.add_issue(7, "Parser", ["Doing"])
    code, out = run("mr", "open", "--story", "7", "--draft")
    assert code == 0 and "!1 opened (draft)" in out
    mr = fake.mrs[1]
    assert mr["title"] == "Draft: Parser" and mr["description"].endswith("Refs #7")
    assert "Closes" not in mr["description"]
    assert len(fake.mr_pipelines[1]) == 1
    # Second call: MR exists, just pushes.
    code, out = run("mr", "open", "--story", "7")
    assert "already open" in out and len(fake.mrs) == 1


def test_mr_open_refuses_main(fake, repo):
    subprocess.run(["git", "switch", "-q", "main"], check=True)
    code, out = run("mr", "open", "--story", "7")
    assert code == 1 and "switch to the story branch" in out


def test_mr_ready_strips_draft_and_starts_pipeline(fake):
    fake.mrs[1] = {"iid": 1, "title": "Draft: Parser", "sha": "abc", "source_branch": "x", "state": "opened"}
    code, out = run("mr", "ready", "1")
    assert code == 0 and fake.mrs[1]["title"] == "Parser"
    assert len(fake.mr_pipelines[1]) == 1 and "gl mr wait 1" in out
    code, out = run("mr", "ready", "1")
    assert "already ready" in out and len(fake.mr_pipelines[1]) == 1


def _mr_with_pipeline(fake, status, sha="abc"):
    fake.mrs[1] = {"iid": 1, "title": "Parser", "sha": "abc", "source_branch": "x", "state": "opened",
                   "detailed_merge_status": "mergeable"}
    fake.mr_pipelines[1] = [{"id": 50, "sha": sha, "status": status, "duration": 75}]


def test_mr_wait_success(fake):
    _mr_with_pipeline(fake, "success")
    code, out = run("mr", "wait", "1")
    assert code == 0
    assert "pipeline #50 success (1m15s)" in out
    assert "approved by Claude Reviewer · 0 open threads · merge status mergeable" in out


def test_mr_wait_failure_shows_clean_log_tail(fake):
    _mr_with_pipeline(fake, "failed")
    fake.jobs[50] = [{"id": 9, "name": "test", "stage": "test", "status": "failed"},
                     {"id": 10, "name": "lint", "stage": "test", "status": "success"}]
    fake.traces[9] = "section_start:1:x\n\x1b[32mok line\x1b[0m\n" + "".join(f"line {i}\n" for i in range(100)) + "FAILED test_x\n"
    code, out = run("mr", "wait", "1", "--log-lines", "5")
    assert code == 1
    assert "--- failed job: test" in out and "FAILED test_x" in out
    assert "line 0\n" not in out and "\x1b" not in out and "section_start" not in out


def test_mr_wait_ignores_pipeline_for_old_sha(fake):
    _mr_with_pipeline(fake, "success", sha="old")
    code, out = run("mr", "wait", "1", "--timeout", "0", "--interval", "0")
    assert code == 1 and "timed out" in out and "not started" in out


def _discussion(did, meta, body, resolved=False, replies=()):
    marker = f"<!-- claude-review {json.dumps(meta)} -->\n" if meta is not None else ""
    notes = [{"body": marker + body, "resolvable": True, "resolved": resolved, "position": {"new_path": "app.py", "new_line": 12},
              "author": {"username": "claude-reviewer"}}]
    notes += [{"body": r, "author": {"username": "aditya"}, "system": False} for r in replies]
    return {"id": did, "notes": notes}


def test_findings_compact(fake):
    fake.mrs[1] = {"iid": 1, "title": "x", "sha": "a", "source_branch": "x", "state": "opened"}
    fake.discussions[1] = [
        _discussion("d1", {"cat": "critical", "file": "app.py", "line": 12, "title": "SQL injection"},
                    "🔴 **Critical** user input in query <sub>footer</sub>"),
        _discussion("d2", {"cat": "optional", "title": "Rename var"}, "💡 nicer name", replies=["won't: matches API"]),
        _discussion("d3", {"cat": "optimization", "title": "Old"}, "x", resolved=True),
        _discussion("d4", None, "human comment"),
        {"id": "sys", "notes": [{"body": "added 1 commit", "resolvable": False}]},
    ]
    code, out = run("mr", "findings", "1")
    assert "d1  CRITICAL     app.py:12  SQL injection" in out
    assert "d2  OPTIONAL" in out and "↳ aditya: won't: matches API" in out
    assert "d4  HUMAN" in out
    assert "d3" not in out and "footer" not in out and "**" not in out
    assert "d3" in run("mr", "findings", "1", "--all")[1]


def test_reply_and_resolve(fake):
    fake.mrs[1] = {"iid": 1, "title": "x", "sha": "a", "source_branch": "x", "state": "opened"}
    fake.discussions[1] = [_discussion("d2", {"cat": "optional"}, "x")]
    code, out = run("mr", "reply", "1", "d2", "-m", "keeping it", "--resolve")
    assert code == 0 and "replied and resolved" in out
    assert fake.discussions[1][0]["notes"][0]["resolved"] is True


def test_merge_only_when_mergeable(fake):
    fake.mrs[1] = {"iid": 1, "title": "x", "sha": "a", "source_branch": "x", "state": "opened",
                   "detailed_merge_status": "discussions_not_resolved"}
    code, out = run("mr", "merge", "1")
    assert code == 1 and "not mergeable yet: discussions_not_resolved" in out
    fake.mrs[1]["detailed_merge_status"] = "mergeable"
    fake.mrs[1]["title"] = "Parse sizes"
    fake.mrs[1]["description"] = "Does things.\n\nRefs #7"
    code, out = run("mr", "merge", "1")
    assert code == 0 and "squashed and merged as 5a5a5a5a" in out
    assert fake.merge_body == {"should_remove_source_branch": True, "squash": True,
                               "squash_commit_message": "Parse sizes\n\nRefs #7"}


def test_main_wait(fake):
    fake.branch_pipelines = [{"id": 60, "sha": "mainsha", "status": "success", "duration": 30}]
    code, out = run("main", "wait")
    assert code == 0 and "pipeline #60 success (0m30s)" in out


def test_http_error_is_one_line(fake):
    code, out = run("story", "status", "999")
    assert code == 1 and out.startswith("gl: ")
    assert "Traceback" not in out


def test_unreachable(monkeypatch):
    monkeypatch.setenv("GITLAB_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("GITLAB_TOKEN", TOKEN)
    code, out = run("whoami")
    assert code == 1 and "cannot reach GitLab" in out


# ---- gl mr defer: one follow-up story per project

def _mr_with_findings(fake):
    fake.mrs[1] = {"iid": 1, "title": "x", "sha": "a", "source_branch": "x", "state": "opened"}
    fake.discussions[1] = [
        _discussion("aaa111", {"cat": "critical", "file": "app.py", "line": 3, "title": "Crash"}, "x"),
        _discussion("bbb222", {"cat": "optional", "file": "fetcher.py", "line": 52, "title": "Retry-After may be a date"}, "x"),
        _discussion("ccc333", {"cat": "optimization", "file": "app.py", "line": 9, "title": "Cache the call"}, "x"),
        _discussion("ddd444", None, "a human comment"),
    ]


def test_defer_all_creates_followup_story_and_resolves(fake):
    _mr_with_findings(fake)
    code, out = run("mr", "defer", "1", "-m", "prototype mode")
    assert code == 0 and "2 finding(s) deferred to #1" in out and "2 follow-ups open" in out
    story = fake.issues[1]
    assert story["title"] == "Follow-ups from code review"
    assert story["labels"] == ["follow-up", "chore", "P3", "S", "To Do"]
    assert "- [ ] Retry-After may be a date (`fetcher.py:52`, OPTIONAL from !1)" in story["description"]
    assert "- [ ] Cache the call (`app.py:9`, OPTIMIZATION from !1)" in story["description"]
    states = {d["id"]: d["notes"][0]["resolved"] for d in fake.discussions[1]}
    assert states == {"aaa111": False, "bbb222": True, "ccc333": True, "ddd444": False}
    reply = fake.discussions[1][1]["notes"][-1]["body"]
    assert reply == "Logged as a follow-up in #1. prototype mode"


def test_defer_reuses_story_and_skips_duplicates(fake):
    _mr_with_findings(fake)
    run("mr", "defer", "1", "bbb")
    fake.mrs[2] = {"iid": 2, "title": "y", "sha": "b", "source_branch": "y", "state": "opened"}
    fake.discussions[2] = [_discussion("eee555", {"cat": "optional", "file": "fetcher.py", "line": 60,
                                                  "title": "Retry-After may be a date"}, "x"),
                           _discussion("fff666", {"cat": "optional", "file": "rank.py", "title": "Name"}, "x")]
    code, out = run("mr", "defer", "2")
    assert code == 0 and len(fake.issues) == 1
    desc = fake.issues[1]["description"]
    assert desc.count("Retry-After may be a date") == 1 and "Name (`rank.py`, OPTIONAL from !2)" in desc
    assert "2 follow-ups open" in out


def test_defer_refuses_critical_and_human_threads(fake):
    _mr_with_findings(fake)
    code, out = run("mr", "defer", "1", "aaa")
    assert code == 1 and "CRITICAL" in out and not fake.issues
    code, out = run("mr", "defer", "1", "ddd")
    assert code == 1 and "isn't a Claude Reviewer finding" in out


def test_defer_nothing_open(fake):
    fake.mrs[1] = {"iid": 1, "title": "x", "sha": "a", "source_branch": "x", "state": "opened"}
    fake.discussions[1] = []
    assert "no open Optimization/Optional findings" in run("mr", "defer", "1")[1]


# ---- 14: resuming a story

def test_show_points_at_open_mr_for_story_in_progress(fake):
    fake.add_issue(5, "Chat", ["Doing"], STORY)
    fake.mrs[3] = {"iid": 3, "title": "Draft: Chat", "description": "x\n\nRefs #5", "source_branch": "5-chat",
                   "state": "opened", "sha": "a"}
    fake.mrs[4] = {"iid": 4, "title": "Other", "description": "Refs #50", "source_branch": "50-x", "state": "opened", "sha": "b"}
    code, out = run("story", "show", "5")
    assert "in progress: branch 5-chat, MR !3 (draft). Continue there" in out
    assert run("story", "branch", "5")[1].strip() == "5-chat !3"


def test_branch_without_mr_falls_back_to_remote_branch(fake, repo):
    subprocess.run(["git", "push", "-q", "origin", "7-parser"], check=True)
    subprocess.run(["git", "fetch", "-q", "origin"], check=True)
    fake.add_issue(7, "Parser", ["Doing"])
    assert run("story", "branch", "7")[1].strip() == "7-parser"
    code, out = run("story", "show", "7")
    assert "branch 7-parser, no MR yet" in out


def test_branch_none(fake, repo):
    fake.add_issue(8, "X", ["To Do"])
    code, out = run("story", "branch", "8")
    assert code == 1 and "no open MR" in out
    assert "in progress" not in run("story", "show", "8")[1]


# ---- 16: loop detection

def _failed_pipe(fake, pid, sha, log):
    fake.mr_pipelines.setdefault(1, []).insert(0, {"id": pid, "sha": sha, "status": "failed", "duration": 60})
    fake.jobs[pid] = [{"id": pid * 10, "name": "test", "stage": "test", "status": "failed"}]
    fake.traces[pid * 10] = log


def _mr(fake, sha):
    fake.mrs[1] = {"iid": 1, "title": "x", "sha": sha, "source_branch": "x", "state": "opened",
                   "detailed_merge_status": "ci_must_pass"}
    fake.discussions.setdefault(1, [])


def test_same_failure_twice_is_flagged(fake):
    _mr(fake, "new")
    _failed_pipe(fake, 50, "old", "2026-11-27T19:31:50.2Z 01O E   ModuleNotFoundError: No module named 'anthropic'\nin 0.75s\n")
    _failed_pipe(fake, 51, "new", "2026-11-27T19:40:12.9Z 01O E   ModuleNotFoundError: No module named 'anthropic'\nin 1.02s\n")
    code, out = run("mr", "wait", "1")
    assert code == 3 and "REPEATED FAILURE: job test failed the same way in pipeline #50" in out


def test_different_failure_is_not_a_loop(fake):
    _mr(fake, "new")
    _failed_pipe(fake, 50, "old", "E   ModuleNotFoundError: No module named 'anthropic'\n")
    _failed_pipe(fake, 51, "new", "E   assert -1 == 3\n")
    code, out = run("mr", "wait", "1")
    assert code == 1 and "REPEATED" not in out


def test_first_failure_is_not_a_loop(fake):
    _mr(fake, "new")
    _failed_pipe(fake, 51, "new", "E   boom\n")
    code, out = run("mr", "wait", "1")
    assert code == 1 and "REPEATED" not in out


def test_critical_raised_again_after_fix_is_flagged(fake):
    _mr(fake, "new")
    fake.mr_pipelines[1] = [{"id": 60, "sha": "new", "status": "failed", "duration": 60}]
    fake.jobs[60] = [{"id": 600, "name": "claude-review", "stage": "review", "status": "failed"}]
    fake.traces[600] = "1 HIGH / Critical finding(s): fix them and push to unblock this MR.\n"
    meta = {"cat": "critical", "file": "app.py", "line": 42, "title": "Out-of-range values crash the page"}
    fake.discussions[1] = [_discussion("old1", meta, "x", resolved=True), _discussion("new1", meta, "x")]
    code, out = run("mr", "wait", "1")
    assert code == 3 and "REPEATED CRITICAL: raised again after a fix attempt: Out-of-range values crash the page" in out


def test_new_critical_is_not_a_repeat(fake):
    _mr(fake, "new")
    fake.mr_pipelines[1] = [{"id": 60, "sha": "new", "status": "failed", "duration": 60}]
    fake.jobs[60] = [{"id": 600, "name": "claude-review", "stage": "review", "status": "failed"}]
    fake.traces[600] = "1 HIGH / Critical finding(s)\n"
    fake.discussions[1] = [_discussion("new1", {"cat": "critical", "file": "app.py", "title": "A"}, "x")]
    code, out = run("mr", "wait", "1")
    assert code == 1 and "REPEATED" not in out
