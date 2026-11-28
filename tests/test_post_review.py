"""Tests for ci-templates/scripts/post_review.py: review scope (full / follow-up / skip) and posting.

Runs the script as the CI job does, inside a real git repo, against an in-memory fake GitLab.
"""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "ci-templates/scripts/post_review.py"
BOT, HUMAN = 99, 1


class FakeMR:
    def __init__(self):
        self.discussions = []  # resolvable finding threads
        self.notes = []  # summary comments
        self.approved = False
        self.clock = 0

    def tick(self):
        self.clock += 1
        return f"2026-11-28T12:00:{self.clock:02d}Z"

    def add_thread(self, meta, body="x", resolved=False):
        marker = f"<!-- claude-review {json.dumps(meta)} -->"
        self.discussions.append({"id": f"d{len(self.discussions) + 1}", "notes": [{
            "author": {"id": BOT, "username": "claude-reviewer"}, "body": f"{marker}\n{body}",
            "resolvable": True, "resolved": resolved, "system": False}]})

    def add_summary(self, sha):
        marker = f"<!-- claude-review {json.dumps({'kind': 'summary', 'sha': sha})} -->"
        self.notes.append({"author": {"id": BOT}, "body": marker + "\n## summary", "created_at": self.tick()})


@pytest.fixture
def fake():
    state = FakeMR()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n)) if n else {}

        def do_GET(self):
            p, q = (self.path.split("?") + [""])[:2]
            first_page = "page=1" in q
            if p.endswith("/user"):
                return self._send(200, {"id": BOT, "username": "claude-reviewer"})
            if p.endswith("/discussions"):
                return self._send(200, state.discussions if first_page else [])
            if p.endswith("/notes"):
                return self._send(200, state.notes if first_page else [])
            if p.endswith("/versions"):
                return self._send(200, [{"base_commit_sha": "b", "start_commit_sha": "s", "head_commit_sha": "h"}])
            self._send(404, {})

        def do_POST(self):
            b, p = self._body(), self.path
            if p.endswith("/discussions"):
                state.discussions.append({"id": f"d{len(state.discussions) + 1}", "notes": [{
                    "author": {"id": BOT}, "body": b["body"], "resolvable": True, "resolved": False}]})
                return self._send(201, {})
            if "/discussions/" in p and p.endswith("/notes"):
                did = p.split("/discussions/")[1].split("/")[0]
                next(d for d in state.discussions if d["id"] == did)["notes"].append(
                    {"author": {"id": BOT}, "body": b["body"], "system": False})
                return self._send(201, {})
            if p.endswith("/notes"):
                state.notes.append({"author": {"id": BOT}, "body": b["body"], "created_at": state.tick()})
                return self._send(201, {})
            if p.endswith("/approve"):
                state.approved = True
            if p.endswith("/unapprove"):
                state.approved = False
            self._send(201, {})

        def do_PUT(self):
            did = self.path.rsplit("/", 1)[1]
            next(d for d in state.discussions if d["id"] == did)["notes"][0]["resolved"] = self._body()["resolved"]
            self._send(200, {})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{srv.server_port}/api/v4"
    yield state
    srv.shutdown()


class Repo:
    """A repo with origin/main and an MR branch, like the job's checkout."""

    def __init__(self, path):
        self.path = path
        path.mkdir()
        self.git("init", "-q", "-b", "main")
        self.commit({"a.py": "a = 1\n", "b.py": "b = 1\n", "unrelated.py": "u = 1\n"}, "base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("switch", "-q", "-c", "feature")

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", *args],
                              cwd=self.path, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files, msg):
        for name, text in files.items():
            (self.path / name).parent.mkdir(parents=True, exist_ok=True)
            (self.path / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", msg)
        return self.head()

    def head(self):
        return self.git("rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path / "repo")


def run(fake, repo, *args):
    env = dict(os.environ, GITLAB_API_URL=fake.url, GITLAB_REVIEW_TOKEN="x", CI_PROJECT_ID="1",
               CI_MERGE_REQUEST_IID="5", CI_MERGE_REQUEST_TARGET_BRANCH_NAME="main",
               CI_COMMIT_SHA=repo.head(), CI_COMMIT_SHORT_SHA=repo.head()[:8])
    r = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=repo.path, env=env, capture_output=True, text=True)
    return r


def prepared(repo):
    p = repo.path
    return (json.loads((p / ".claude-review-scope.json").read_text()),
            (p / ".claude-review-diff.patch").read_text(),
            (p / ".claude-review-scope.md").read_text())


def review(fake, repo, findings=()):
    (repo.path / ".claude-review.json").write_text(json.dumps(
        {"summary": "ok", "findings": list(findings), "addressed_threads": []}))
    return run(fake, repo, ".claude-review.json")


def test_first_review_is_full(fake, repo):
    repo.commit({"a.py": "a = 2\n", "b.py": "b = 2\n"}, "work")
    r = run(fake, repo, "--prepare")
    assert r.stdout.strip() == "review"
    scope, patch, text = prepared(repo)
    assert scope["mode"] == "full" and scope["reason"] == "first review"
    assert "+a = 2" in patch and "+b = 2" in patch
    assert text.startswith("Full review")


def test_summary_records_full_sha(fake, repo):
    head = repo.commit({"a.py": "a = 2\n"}, "work")
    run(fake, repo, "--prepare")
    assert review(fake, repo).returncode == 0
    assert f'"sha":"{head}"' in fake.notes[-1]["body"] and fake.approved


def test_follow_up_reviews_only_new_changes(fake, repo):
    first = repo.commit({"a.py": "a = 2\n", "b.py": "b = 2\n"}, "work")
    fake.add_summary(first)
    repo.commit({"a.py": "a = 3\n"}, "fix")
    run(fake, repo, "--prepare")
    scope, patch, text = prepared(repo)
    assert scope["mode"] == "incremental" and scope["base"] == first
    assert scope["changed_files"] == ["a.py"] and scope["critical_files"] == []
    assert "-a = 2" in patch and "+a = 3" in patch  # since last review, not since main
    assert "b.py" not in patch
    assert first[:12] in text
    review(fake, repo)
    assert f"changes since {first[:8]}" in fake.notes[-1]["body"]


def test_follow_up_includes_files_behind_open_criticals(fake, repo):
    first = repo.commit({"a.py": "a = 2\n", "b.py": "b = 2\n"}, "work")
    fake.add_summary(first)
    fake.add_thread({"cat": "critical", "file": "b.py", "line": 1, "title": "bad b"})
    fake.add_thread({"cat": "critical", "file": "a.py", "line": 1, "title": "old", }, resolved=True)
    repo.commit({"a.py": "a = 3\n"}, "fix")
    run(fake, repo, "--prepare")
    scope, patch, _ = prepared(repo)
    assert scope["critical_files"] == ["b.py"] and scope["changed_files"] == ["a.py"]
    assert "-b = 1" in patch and "+b = 2" in patch  # whole MR diff for b.py
    assert "+a = 3" in patch


def test_skip_when_nothing_in_mr_files_changed(fake, repo):
    first = repo.commit({"a.py": "a = 2\n"}, "work")
    fake.add_summary(first)
    repo.commit({}, "empty commit, e.g. a re-push")
    r = run(fake, repo, "--prepare")
    assert r.stdout.strip() == "skip"
    r = run(fake, repo, "--unchanged")
    assert r.returncode == 0 and fake.approved
    assert "no new changes" in fake.notes[-1]["body"]
    assert f'"sha":"{repo.head()}"' in fake.notes[-1]["body"]  # next run diffs from here


def test_skip_resolves_criticals_on_files_the_mr_no_longer_touches(fake, repo):
    first = repo.commit({"a.py": "a = 2\n", "b.py": "b = 2\n"}, "work")
    fake.add_summary(first)
    fake.add_thread({"cat": "critical", "file": "b.py", "line": 1, "title": "bad b"})
    repo.commit({"b.py": "b = 1\n"}, "revert b.py")
    assert run(fake, repo, "--prepare").stdout.strip() == "skip"
    run(fake, repo, "--unchanged")
    assert fake.discussions[0]["notes"][0]["resolved"] is True


@pytest.mark.parametrize("case", ["rerun", "rebase", "fileless_critical"])
def test_falls_back_to_full_review(fake, repo, case):
    first = repo.commit({"a.py": "a = 2\n"}, "work")
    if case == "rerun":
        fake.add_summary(first)
    elif case == "rebase":
        fake.add_summary(first)
        repo.git("reset", "-q", "--hard", "HEAD~1")
        repo.commit({"a.py": "a = 5\n"}, "rewritten")
    else:
        fake.add_summary(first)
        fake.add_thread({"cat": "critical", "file": None, "title": "general"})
        repo.commit({"a.py": "a = 3\n"}, "fix")
    assert run(fake, repo, "--prepare").stdout.strip() == "review"
    scope, patch, _ = prepared(repo)
    assert scope["mode"] == "full"
    assert "-a = 1" in patch  # diff against main


def test_uses_latest_summary_and_ignores_other_notes(fake, repo):
    first = repo.commit({"a.py": "a = 2\n"}, "one")
    second = repo.commit({"a.py": "a = 3\n"}, "two")
    fake.add_summary(first)
    fake.add_summary(second)
    fake.notes.append({"author": {"id": HUMAN}, "created_at": fake.tick(),
                       "body": f'<!-- claude-review {{"kind": "summary", "sha": "{first}"}} -->'})
    fake.notes.append({"author": {"id": BOT}, "created_at": fake.tick(),
                       "body": "<!-- claude-review {} -->\nreview failed"})
    repo.commit({"a.py": "a = 4\n"}, "three")
    run(fake, repo, "--prepare")
    scope, patch, _ = prepared(repo)
    assert scope["base"] == second and "-a = 3" in patch


def test_criticals_still_fail_the_job(fake, repo):
    repo.commit({"a.py": "a = 2\n"}, "work")
    run(fake, repo, "--prepare")
    r = review(fake, repo, [{"category": "critical", "file": "a.py", "line": 1, "snippet": "a = 2",
                             "title": "bad", "body": "fix"}])
    assert r.returncode != 0 and not fake.approved


# ---- R3: lockfiles, generated files and docs-only MRs

def test_lockfiles_and_generated_files_left_out_of_diff(fake, repo):
    repo.commit({"a.py": "a = 2\n", "package-lock.json": "{}\n", "dist/app.min.js": "x\n",
                 "web/dist/bundle.js": "y\n", "api_pb2.py": "z\n"}, "work")
    assert run(fake, repo, "--prepare").stdout.strip() == "review"
    scope, patch, text = prepared(repo)
    assert "+a = 2" in patch
    for f in ("package-lock.json", "app.min.js", "bundle.js", "api_pb2.py"):
        assert f not in patch
    assert "package-lock.json" in scope["excluded"] and "package-lock.json" in text


def test_review_exclude_variable_adds_patterns(fake, repo, monkeypatch):
    repo.commit({"a.py": "a = 2\n", "fixtures/big.json": "{}\n", "x.generated.ts": "g\n"}, "work")
    monkeypatch.setenv("REVIEW_EXCLUDE", "fixtures/, *.generated.ts")
    run(fake, repo, "--prepare")
    _, patch, _ = prepared(repo)
    assert "+a = 2" in patch and "big.json" not in patch and "generated" not in patch


@pytest.mark.parametrize("files", [
    {"README.md": "docs\n", "docs/guide.rst": "x\n"},
    {"poetry.lock": "x\n"},
    {"CHANGELOG.md": "x\n", "uv.lock": "x\n", "img/logo.png": "x\n"},
])
def test_trivial_mr_skips_claude(fake, repo, files):
    repo.commit(files, "docs")
    assert run(fake, repo, "--prepare").stdout.strip() == "skip"
    r = run(fake, repo, "--unchanged")
    assert r.returncode == 0 and fake.approved
    assert "nothing to review" in fake.notes[-1]["body"]
    assert '"kind":"summary"' in fake.notes[-1]["body"]


@pytest.mark.parametrize("files", [
    {"CLAUDE.md": "new rule\n"},
    {"requirements.txt": "flask==3.0.0\n"},
    {"README.md": "x\n", "app.py": "print(1)\n"},
])
def test_these_still_get_reviewed(fake, repo, files):
    repo.commit(files, "change")
    assert run(fake, repo, "--prepare").stdout.strip() == "review"


def test_docs_only_follow_up_push_skips(fake, repo):
    first = repo.commit({"a.py": "a = 2\n"}, "code")
    fake.add_summary(first)
    repo.commit({"README.md": "explain\n"}, "docs")
    assert run(fake, repo, "--prepare").stdout.strip() == "skip"
    run(fake, repo, "--unchanged")
    assert "no new changes" in fake.notes[-1]["body"]


def test_docs_reviewed_alongside_code_in_follow_up(fake, repo):
    first = repo.commit({"a.py": "a = 2\n"}, "code")
    fake.add_summary(first)
    repo.commit({"README.md": "explain\n", "a.py": "a = 3\n"}, "both")
    run(fake, repo, "--prepare")
    scope, patch, _ = prepared(repo)
    assert scope["changed_files"] == ["README.md", "a.py"] and "+explain" in patch


def test_trivial_skip_resolves_old_criticals(fake, repo):
    repo.commit({"a.py": "a = 2\n"}, "code")
    fake.add_summary(repo.head())
    fake.add_thread({"cat": "critical", "file": "a.py", "line": 1, "title": "bad"})
    repo.commit({"a.py": "a = 1\n", "README.md": "x\n"}, "revert code, keep docs")
    assert run(fake, repo, "--prepare").stdout.strip() == "skip"
    run(fake, repo, "--unchanged")
    assert fake.discussions[0]["notes"][0]["resolved"] is True


# ---- R5: model by diff size

def model_for(fake, repo, monkeypatch, n_lines, **env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    repo.commit({"a.py": "".join(f"x{i} = {i}\n" for i in range(n_lines))}, "work")
    run(fake, repo, "--prepare")
    scope, _, _ = prepared(repo)
    return scope, (repo.path / ".claude-review-model").read_text().strip()


def test_small_diff_uses_sonnet(fake, repo, monkeypatch):
    scope, model = model_for(fake, repo, monkeypatch, 50)
    assert model == "sonnet" and scope["changed_lines"] == 51  # 50 added + the removed "a = 1"


def test_large_diff_uses_opus(fake, repo, monkeypatch):
    assert model_for(fake, repo, monkeypatch, 450)[1] == "opus"


def test_threshold_and_models_configurable(fake, repo, monkeypatch):
    _, model = model_for(fake, repo, monkeypatch, 50, REVIEW_SMALL_DIFF_LINES="20",
                         REVIEW_MODEL_LARGE="claude-opus-5-5")
    assert model == "claude-opus-5-5"


def test_review_model_forces_one_model(fake, repo, monkeypatch):
    assert model_for(fake, repo, monkeypatch, 450, REVIEW_MODEL="sonnet")[1] == "sonnet"


def test_lockfile_lines_dont_count(fake, repo):
    repo.commit({"a.py": "a = 2\n", "package-lock.json": "".join(f"{i}\n" for i in range(5000))}, "work")
    run(fake, repo, "--prepare")
    scope, _, _ = prepared(repo)
    assert scope["changed_lines"] == 2 and scope["model"] == "sonnet"


def test_summary_shows_model(fake, repo, monkeypatch):
    model_for(fake, repo, monkeypatch, 10)
    review(fake, repo)
    assert "11 changed lines, sonnet" in fake.notes[-1]["body"]


# ---- R4: turn cap by diff size

def test_turn_cap_small_and_large(fake, repo, monkeypatch):
    scope, _ = model_for(fake, repo, monkeypatch, 50)
    assert scope["max_turns"] == 15 and (repo.path / ".claude-review-turns").read_text().strip() == "15"


def test_turn_cap_large_diff(fake, repo, monkeypatch):
    assert model_for(fake, repo, monkeypatch, 450)[0]["max_turns"] == 25


def test_turn_cap_configurable(fake, repo, monkeypatch):
    scope, _ = model_for(fake, repo, monkeypatch, 50, REVIEW_MAX_TURNS="10")
    assert scope["max_turns"] == 10
