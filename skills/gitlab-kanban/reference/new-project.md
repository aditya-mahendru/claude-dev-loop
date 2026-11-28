# Starting a new project

## 1. Create it

Run from anywhere (it clones into `~/Projects` unless `--dir` says otherwise):

```bash
gl project create "Budget Bot" --description "Telegram bot that tracks spending."   # --template none for non-Python
```

In one step this:
- creates `workspace/budget-bot` (private, `main` protected by the group default) with the merge gates: pipeline must pass, all threads resolved, squash on merge, branch deleted after merge
- creates story **#1 "Set up the project"** in Doing, with checkable criteria
- clones it to `~/Projects/budget-bot` on branch `1-setup` and adds the template files, uncommitted:
  - `.gitlab-ci.yml`, `.pre-commit-config.yaml`, `.gitignore`, `.gitlab/issue_templates/Story.md`, `CLAUDE.md`
  - `scripts/check`: pre-commit plus the tests in one command, one line of output
  - `.claude/settings.json`: allows the routine commands (`gl`, `git`, `scripts/check`, `pre-commit`, `pytest`, `ruff`) so auto mode doesn't send them to its classifier, and a hook (`.claude/hooks/tidy.sh`) that runs the pre-commit fixers on every file Claude edits
  - for Python: `.python-version` (3.12, the CI image's version), `requirements-dev.txt`, `pytest.ini`, `.coveragerc`

If its output says `protected: NONE`, stop and tell Aditya: `main` must be protected before any work.

## 2. Work story #1 like any story

`cd` into the clone, then follow the story loop in `SKILL.md` from step 3 (it's already in Doing, on its branch):

- **`CLAUDE.md`**: fill in the stack, where secrets live (e.g. "reads `BOT_TOKEN` from `.env`, never committed") and every decision Aditya has made. The reviewer enforces it, and it stops later sessions from re-researching settled questions. Ask about anything you'd otherwise guess.
- **Tests**: write at least one real test. Not Python: replace the `test` job and coverage path in `.gitlab-ci.yml` with the language's tool, coverage as Cobertura XML, every tool pinned to an exact version, and add that language's pre-commit hooks.
- `pre-commit install`, `pre-commit run --all-files`, commit (`Refs #1`), `gl mr open --story 1 --draft`, `gl mr ready`, `gl mr wait`, fix findings, `gl mr merge`, `gl main wait`, verify, `gl story close 1`.

## 3. Fill the board

Draft the stories as a list (title, type, priority, size, goal, criteria), get Aditya's approval, then create each:

```bash
gl story create --title "…" --labels feature,P2,S --status "To Do" --body @story.md
```

Keep stories S or M; split L. Then `run-stories 2 3 4 …`, or one story per session.

## Pinned versions

CI images are pinned to digests, dev tools to exact versions, Claude Code in CI to `CLAUDE_CODE_VERSION` in `workspace/ci-templates/claude-review.yml` (the job fails if a different version installs), and the Docker stack to exact tags. Never switch anything back to `:latest`. Upgrade one thing at a time, in its own MR. Stack: change the tag, `docker compose pull && docker compose up -d`; GitLab goes up one minor version at a time, runner on the same major.minor.

## The reviewer

Every non-draft MR is reviewed by the `claude-review` job (posting as **Claude Reviewer**), from `workspace/ci-templates` (`claude-review.yml`, `review-prompt.md`, `scripts/post_review.py`). Change it there, through an MR, never per project.
