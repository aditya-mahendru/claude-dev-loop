# claude-dev-loop

A local dev loop where Claude Code takes stories from a GitLab board, works each one in a branch and merge request, gets reviewed by a second Claude in CI, and closes the story itself once it has checked the result on `main`.

```
board story ──▶ Claude Code (gitlab-kanban skill) ──▶ branch + draft MR
                                                       │  gl mr ready
                                                       ▼
            lint · test · gitleaks · trivy · sonar · claude-review
                                                       │  findings: CRITICAL / OPTIMIZATION / OPTIONAL
                                                       ▼
                 fix all, push once ──▶ merge ──▶ verify on main ──▶ close story
```

Everything runs on one Mac in Docker: GitLab CE, a GitLab Runner, SonarQube.

## What's here

| Path | What it is |
|---|---|
| `skills/gitlab-kanban/` | The Claude Code skill: `SKILL.md` (the workflow), `reference/` (setup, new projects, raw API), `scripts/gl`, `scripts/run-stories` |
| `skills/gitlab-kanban/scripts/gl` | Small GitLab CLI (Python standard library only). Each command prints a line or two instead of API JSON, so sessions stay cheap |
| `skills/gitlab-kanban/scripts/run-stories` | Works through stories one fresh `claude -p` session at a time; resumes interrupted stories on their branch, caps each story's spend (`MAX_BUDGET_USD`, default $5) and asks before letting one spend more; stops at the first story that isn't Closed; logs tokens per run to `token-usage.csv` |
| `ci-templates/` | The shared review job (`claude-review.yml`), the reviewer's prompt and `post_review.py`. Lives in GitLab as `workspace/ci-templates`; projects `include` it |
| `stack/docker-compose.yml` | GitLab CE, runner, SonarQube and its Postgres, every image pinned |
| `skills/gitlab-kanban/templates/` | Files `gl project create` adds to a new project: pipeline, pre-commit hooks, `.gitignore`, story template, `CLAUDE.md`, Python test setup |
| `tests/` | Tests for `gl` against a fake GitLab |

## Install

1. Start the stack: `cd stack && cp .env.example .env`, set the password in `.env`, then `docker compose up -d` (first boot takes a few minutes). Web UI at http://127.0.0.1:8929.
2. Install the skill and commands:
   ```bash
   cp -R skills/gitlab-kanban ~/.claude/skills/
   mkdir -p ~/.local/bin
   ln -sf ~/.claude/skills/gitlab-kanban/scripts/gl ~/.local/bin/gl
   ln -sf ~/.claude/skills/gitlab-kanban/scripts/run-stories ~/.local/bin/run-stories
   ```
3. Token, CI variables and the rest: `skills/gitlab-kanban/reference/setup.md`.
4. In each project, add `.claude-runs/` and `token-usage.csv` to `.gitignore`.

## Use

New project (creates it on GitLab with the merge gates, opens setup story #1, clones it with the templates):

```bash
gl project create "Budget Bot" --description "Telegram bot that tracks spending."
cd ~/Projects/budget-bot && claude
> Use the gitlab-kanban skill and work on story #1.
```


Interactive, one story per session (start Claude Code from the project folder):

```
claude
> Use the gitlab-kanban skill and work on story #6.
```

Unattended, several stories in a row:

```bash
cd ~/Projects/fitcheck
run-stories 6 7 8 9
```

## Why it's shaped like this

Measured on a real 5-story session: context grew from 54K to 303K tokens, so the last story cost almost twice the first, and polling and raw `curl` output made up about a quarter of the input. The changes:

- **One story per session** (`run-stories` starts each one fresh)
- **`gl` instead of curl**, with `gl mr wait` blocking until the pipeline ends instead of polling
- **Draft MRs** skip the review; `gl mr ready` triggers one full review when the story is done
- **Fix every finding, push once**
- **Follow-up reviews cover only what changed** since the last reviewed commit, plus the files behind open critical threads; a push that changes none of the MR's files skips Claude entirely
- **Trivial MRs aren't reviewed**: an MR (or push) touching only docs, images, lockfiles or generated files skips Claude, and lockfiles and generated files never reach the diff
- **Sonnet for small diffs**: up to 400 changed lines the reviewer runs on Sonnet, larger diffs on Opus (`REVIEW_SMALL_DIFF_LINES`, `REVIEW_MODEL_SMALL`, `REVIEW_MODEL_LARGE`, or `REVIEW_MODEL` to force one)
- **Decisions in the project's `CLAUDE.md`**, and Blocked instead of researching when something is missing

## Review grades

- 🔴 **CRITICAL**: fails the review job, so the MR can't merge until the code is fixed. Resolving the thread isn't enough.
- ⚡ **OPTIMIZATION** and 💡 **OPTIONAL**: can be pushed back on with a reason; the reviewer reads replies and doesn't post the same point again.

## Tests

```bash
python3 -m pip install pytest
python3 -m pytest tests -q
```

## Notes

- Meant for one machine: every port is bound to 127.0.0.1, so nothing is reachable from your network.
- No secrets live in this repo. The database password goes in `stack/.env` (git-ignored), tokens in the macOS Keychain and in masked GitLab CI variables.
