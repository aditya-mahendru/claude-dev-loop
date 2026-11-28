---
name: gitlab-kanban
description: Work stories on Aditya's local GitLab board (http://127.0.0.1:8929) — move cards, branch, open MRs, handle Claude Reviewer findings, merge, verify and close — using the gl command. Use whenever work should be tracked on the board or a Workspace project is involved.
---

# GitLab Kanban workflow

Work one story from the board to Closed: plan, branch, MR, review, merge, verify, close. All GitLab actions go through `gl` (in this skill's `scripts/`; `gl -h` lists commands). It returns a line or two per call, so the context stays small.

## Rules

- **One story per session.** Finish (or block) one story, then stop. The board holds the state, so nothing is lost.
- **Always `gl`, never raw `curl`.** If `gl` can't do something, see `reference/api.md`.
- **Draft until done.** Open the MR as a draft, mark it ready only when the story is complete and `scripts/check` passes. That gives one full review instead of one per push.
- **One check per push.** Run `scripts/check` (pre-commit plus tests, one line of output) once before each push, not pytest and pre-commit separately. No `scripts/check`? `pre-commit run --all-files && <the project's test command>` in one call. Edited files are tidied by a hook, so don't reformat by hand.
- **Batch fixes.** Fix every review finding, then push once.
- **Batch edits.** Make all the changes to a file in one edit where you can, and don't re-read a file you just edited or wrote: you already know what's in it.
- **Don't research, ask.** Project decisions live in the project's `CLAUDE.md`. If something isn't there and you'd have to guess or look it up, move the story to Blocked with a comment saying exactly what you need. At most 3 lookups (web pages, docs, probing an outside service) for any one question: if they haven't answered it, Block. Never sleep and retry a rate-limited site.
- **Live checks: one per story.** Calls to real APIs or services cost money and give different answers each time. Do at most one live run per story to confirm the real thing works; anything you'd check again goes in a test with the call mocked.
- **Never print the token.** No `echo $GITLAB_TOKEN`, `env` dumps or `set -x`.
- Nothing is pushed to `main` directly; it's protected.

## Start

`gl whoami`. If it fails: GitLab isn't running or the token is missing; follow `reference/setup.md` and stop rather than work around it. Run everything from the project's repo folder.

## The story loop

1. **Read**: `gl story show N`. Unclear criteria, or a dependency not Closed (`gl stories`): Blocked. If it says **in progress**, the story was interrupted: `git switch` to that branch, `git pull`, and continue from the first unticked criterion with the MR it names (`gl mr findings M` if it's out of draft). Don't start a new branch or MR.
2. **Start**: `gl story move N Doing -m "Plan: …"` (2–4 lines). `git switch main && git pull`, then `git switch -c N-short-slug`.
3. **Build**: small commits ending `Refs #N`. `scripts/check` before every push. Tick criteria as they're met: `gl story tick N "unique words from the criterion"`.
4. **Open the MR early, as a draft**: `gl mr open --story N --draft`. Later pushes: plain `git push`.
5. **Ready for review**: when every criterion is met locally, `gl mr ready M`, then `gl mr wait M` (blocks until the pipeline ends; prints success, or the failed job's last 40 log lines).
6. **Respond to the review**: `gl mr findings M`.
   - **CRITICAL**: must be fixed; never resolve one without fixing the code. If you're certain it's wrong, reply with evidence and tell Aditya, but don't resolve it.
   - **OPTIMIZATION / OPTIONAL**: fix it, or decline with one of two reasons:
     - *Not a problem here*, with evidence (the input can't occur, a test shows it's handled, `CLAUDE.md` decides otherwise): `gl mr reply M <thread> -m "evidence" --resolve`.
     - *Real, but not this story's*: `gl mr defer M <thread>` adds it to the project's one **Follow-ups from code review** story (labels `follow-up`, `P3`) and resolves the thread.

     "Out of scope", "hackathon scope", "rare" or "not worth it" alone aren't reasons. Anything that can crash on outside input (HTTP responses, model output, files) or lose data is fixed or deferred, never just resolved.
   - **Prototype mode** (`CLAUDE.md` says `Prototype mode: true`): the goal is basic working code. Fix CRITICAL only, and send every Optimization/Optional finding to the follow-up story in one call: `gl mr defer M`.
   - Fix everything, push once, `gl mr wait M` again.
   - **`REPEATED FAILURE` or `REPEATED CRITICAL`** from `gl mr wait` (exit code 3): your last fix didn't change the outcome. Don't try a third time: move the story to Blocked with the error and what you tried.
7. **Merge**: `gl mr merge M` squashes the MR into one commit and deletes the branch (only works when the pipeline is green, it's approved and all threads are resolved). Then `gl main wait`: its result is the test run on `main`, so don't run the suite again locally.
8. **Verify and close**: `gl story move N Review`, check every criterion with evidence (the `main` pipeline, the diff, the one live run), then `gl story close N -m "summary: what changed, how each criterion was verified, MR !M, follow-ups"`. Create follow-up stories with `gl story create` instead of leaving loose ends. If a check fails: back to Doing, new branch and MR.

**Blocked** at any point: `gl story move N Blocked -m "exactly what's needed and from whom"`, say so in the chat, and stop.

## Board conventions

Columns: Open → To Do → Doing → Review → Blocked → Closed (`gl story move` keeps exactly one status). Every story has one type (`feature` `bug` `chore` `spike`), one priority (`P1`–`P3`) and one size (`S` `M` `L`; split `L`). Criteria must be checkable: a test, a command, something visible.

## More, only when needed

- `reference/setup.md`: install, token, starting Docker, password reset
- `reference/new-project.md`: starting a new project (`gl project create`, then setup story #1), pinned versions
- `reference/api.md`: raw API calls for anything `gl` doesn't cover
- Unattended runs over several stories: `scripts/run-stories 6 7 8` (one fresh session per story; logs tokens to `token-usage.csv`)

End of a session: one or two lines on what closed, what's in progress, what's blocked.
