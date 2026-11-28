# Starting a new project

`main` is protected in every Workspace project (push: no one, merge: maintainers; the group default applies it to new projects), so setup goes through an MR too.

1. Ask Aditya where projects live locally if unknown (e.g. `~/Projects`).
2. Create it (see `api.md` for the call): `POST /projects` with `name`, `path`, `namespace_id: 3`, `initialize_with_readme: true`, `visibility: "private"`.
3. Merge gates: `PUT /projects/:id` with `only_allow_merge_if_pipeline_succeeds: true`, `only_allow_merge_if_all_discussions_are_resolved: true`, `remove_source_branch_after_merge: true`, `squash_option: "always"` (one commit per MR on `main`).
4. `git clone http://127.0.0.1:8929/workspace/<path>.git`, `cd` into it, `git switch -c setup`, and add:
   - `.gitlab/issue_templates/Story.md` (template below)
   - `.gitlab-ci.yml` and `.pre-commit-config.yaml` from `project-template/` in this repo (or from `workspace/sandbox`)
   - the language's test setup in place of sandbox's Python one (`test` job, dev requirements, config), coverage as Cobertura XML so it reaches GitLab and SonarQube, every tool pinned to an exact version
   - `CLAUDE.md`: the project's conventions **and decisions** (stack, where secrets live, e.g. "the app reads `ANTHROPIC_API_KEY` from `.env`, never committed"). The reviewer enforces it, and it stops sessions from re-researching settled questions.
5. `pre-commit install`, then `gl mr open --story <setup story> --draft`, `gl mr ready`, `gl mr wait`, `gl mr merge`.
6. Stories: draft the list, get Aditya's approval, then `gl story create --title … --labels feature,P2,M --body @story.md --status "To Do"`.

## Story template

```markdown
## Goal
As a <user>, I want <thing> so that <benefit>.

## Acceptance criteria
- [ ] ...
- [ ] ...

## Notes
Dependencies (#N), links, decisions, open questions.
```

## Pinned versions

CI images are pinned to digests, dev tools to exact versions, Claude Code in CI to `CLAUDE_CODE_VERSION` in `workspace/ci-templates/claude-review.yml` (the job fails if a different version installs), and the Docker stack to exact tags. Never switch anything back to `:latest`. Upgrade one thing at a time, in its own MR. Stack: change the tag, `docker compose pull && docker compose up -d`; GitLab goes up one minor version at a time, runner on the same major.minor.

## The reviewer

Every non-draft MR is reviewed by the `claude-review` job (posting as **Claude Reviewer**), from `workspace/ci-templates` (`claude-review.yml`, `review-prompt.md`, `scripts/post_review.py`). Change it there, through an MR, never per project.
