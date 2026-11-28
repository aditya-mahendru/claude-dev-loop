# {{name}}

{{description}}

Prototype mode: false

(`true` while building a prototype or hackathon entry: review findings other than Critical go to
the follow-up story instead of being fixed. Set it back to `false` when the code is meant to last.)

## Decisions

Settled choices, so nobody re-researches them. Add to this as decisions are made.

- Runtime: {{runtime}}
- Stack: (framework, database, main libraries)
- Secrets: read from `.env`, which is git-ignored and never committed
- (anything else decided: libraries, APIs, models, hosting)

## Conventions

- Work is tracked as stories on the GitLab board; branches are `N-short-slug`, commits end `Refs #N`.
- Every change has tests. Run `scripts/check` before pushing: it runs pre-commit and the tests and prints one line.
- Edited files are tidied automatically (a hook runs the pre-commit fixers on them), so don't reformat by hand.
- Keep functions small and named for what they do; no dead code or commented-out code.
