"""Tests for `gl project create` against a fake GitLab and a local bare repo."""

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

GL_PATH = Path(__file__).resolve().parents[1] / "skills/gitlab-kanban/scripts/gl"
loader = importlib.machinery.SourceFileLoader("gl_project", str(GL_PATH))
spec = importlib.util.spec_from_loader("gl_project", loader)
gl = importlib.util.module_from_spec(spec)
loader.exec_module(gl)


class Fake:
    def __init__(self):
        self.project = None
        self.issues = []
        self.protected = ["main"]
        self.ignore_squash = False


@pytest.fixture
def fake(monkeypatch, tmp_path):
    state = Fake()
    git_base = tmp_path / "git"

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
            if self.path == "/api/v4/groups/workspace":
                return self._send(200, {"id": 3})
            if self.path.endswith("/protected_branches"):
                return self._send(200, [{"name": n} for n in state.protected])
            self._send(404, {})

        def do_POST(self):
            b = self._body()
            if self.path == "/api/v4/projects":
                state.project = dict(b, id=42, path_with_namespace=f"workspace/{b['path']}")
                # Stand in for GitLab's repo: a bare repo with a README on main.
                bare = git_base / "workspace" / f"{b['path']}.git"
                seed = git_base / "seed"
                subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
                subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
                (seed / "README.md").write_text("# x\n")
                g = ["git", "-C", str(seed), "-c", "user.email=a@b", "-c", "user.name=a"]
                subprocess.run(g + ["add", "-A"], check=True)
                subprocess.run(g + ["commit", "-qm", "init"], check=True)
                subprocess.run(g + ["push", "-q", str(bare), "main"], check=True)
                return self._send(201, state.project)
            if self.path == "/api/v4/projects/42/issues":
                state.issues.append(b)
                return self._send(201, {"iid": len(state.issues), "title": b["title"]})
            self._send(404, {})

        def do_PUT(self):
            if self.path == "/api/v4/projects/42":
                b = self._body()
                if state.ignore_squash:
                    b.pop("squash_option")
                state.project.update(b)
                return self._send(200, state.project)
            self._send(404, {})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("GITLAB_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("GITLAB_TOKEN", "t")
    monkeypatch.setenv("GL_GIT_BASE", str(git_base))
    yield state
    srv.shutdown()


def run(*args):
    import contextlib
    import io
    buf = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            gl.main(list(args))
        except SystemExit as e:
            code = e.code or 0
    return code, buf.getvalue()


def test_create_python_project(fake, tmp_path):
    code, out = run("project", "create", "Budget Bot", "--description", "Tracks spending.", "--dir", str(tmp_path / "Projects"))
    assert code == 0, out
    p = fake.project
    assert p["path"] == "budget-bot" and p["namespace_id"] == 3 and p["visibility"] == "private"
    assert p["squash_option"] == "always" and p["only_allow_merge_if_pipeline_succeeds"] is True
    assert p["only_allow_merge_if_all_discussions_are_resolved"] and p["remove_source_branch_after_merge"]

    story = fake.issues[0]
    assert story["labels"] == "chore,P1,S,Doing" and "- [ ] `CLAUDE.md` records" in story["description"]

    repo = tmp_path / "Projects" / "budget-bot"
    branch = subprocess.run(["git", "-C", str(repo), "branch", "--show-current"], capture_output=True, text=True).stdout
    assert branch.strip() == "1-setup"
    for f in (".gitlab-ci.yml", ".pre-commit-config.yaml", ".gitignore", ".gitlab/issue_templates/Story.md",
              "CLAUDE.md", "pytest.ini", "requirements-dev.txt", ".coveragerc", "README.md",
              ".python-version", ".claude/settings.json", ".claude/hooks/tidy.sh", "scripts/check"):
        assert (repo / f).exists(), f
    for f in (".claude/hooks/tidy.sh", "scripts/check"):
        assert os.access(repo / f, os.X_OK), f"{f} should be executable"
    assert (repo / ".python-version").read_text().strip() == "3.12"
    assert "requirements.txt" in (repo / ".gitlab-ci.yml").read_text()
    settings = json.loads((repo / ".claude/settings.json").read_text())
    assert "Bash(gl *)" in settings["permissions"]["allow"]
    assert settings["hooks"]["PostToolUse"][0]["matcher"] == "Edit|Write"
    claude_md = (repo / "CLAUDE.md").read_text()
    assert claude_md.startswith("# Budget Bot\n\nTracks spending.") and "{{" not in claude_md
    assert "Runtime: Python 3.12, the same as the CI image" in claude_md and "scripts/check" in claude_md
    assert "story #1 (Doing)" in out and "protected: main" in out and "gl mr open --story 1 --draft" in out


def test_template_none_skips_python_files(fake, tmp_path):
    code, out = run("project", "create", "Web App", "--template", "none", "--dir", str(tmp_path))
    assert code == 0, out
    repo = tmp_path / "web-app"
    assert (repo / "CLAUDE.md").exists() and not (repo / "pytest.ini").exists()
    assert not (repo / ".python-version").exists() and (repo / "scripts/check").exists()
    assert "must match the CI image" in (repo / "CLAUDE.md").read_text()


def test_existing_folder_is_refused_before_anything_is_created(fake, tmp_path):
    (tmp_path / "budget-bot").mkdir()
    code, out = run("project", "create", "Budget Bot", "--dir", str(tmp_path))
    assert code == 1 and "already exists" in out and fake.project is None


def test_settings_that_dont_stick_are_reported(fake, tmp_path):
    fake.ignore_squash = True
    code, out = run("project", "create", "Budget Bot", "--dir", str(tmp_path))
    assert code == 1 and "squash_option" in out


def test_unprotected_main_is_flagged(fake, tmp_path):
    fake.protected = []
    code, out = run("project", "create", "Budget Bot", "--dir", str(tmp_path))
    assert code == 0 and "NONE - protect main!" in out
