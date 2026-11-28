# {{name}}

{{description}}

## Decisions

Settled choices, so nobody re-researches them. Add to this as decisions are made.

- Stack: (language, framework, database)
- Secrets: read from `.env`, which is git-ignored and never committed
- (anything else decided: libraries, APIs, models, hosting)

## Conventions

- Work is tracked as stories on the GitLab board; branches are `N-short-slug`, commits end `Refs #N`.
- Every change has tests; `pre-commit run --all-files` and the tests pass before pushing.
- Keep functions small and named for what they do; no dead code or commented-out code.
