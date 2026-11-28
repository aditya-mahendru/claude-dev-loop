# Setup and troubleshooting

## The stack

GitLab CE, its runner, SonarQube and SonarQube's Postgres run from Aditya's `docker-compose.yml` (in this repo under `stack/`), as containers `gitlab`, `gitlab-runner`, `sonarqube`, `sonar-db` on the `devtools` network.

- Web: `http://127.0.0.1:8929` (use `127.0.0.1`, not `localhost`: browsers force https on `localhost`)
- Group: **Workspace** (`workspace`, id 3). Board: `/groups/workspace/-/boards`
- CI jobs reach GitLab at `http://gitlab:8929` and SonarQube at `http://sonarqube:9000`, never `localhost`.

**GitLab not reachable** (`gl: cannot reach GitLab`): check `docker ps --filter name=gitlab --format '{{.Names}} {{.Status}}'`. If it's not running, ask Aditya which folder holds his `docker-compose.yml`, run `docker compose up -d` there, and wait for `(healthy)` (a few minutes). Never run `docker compose down -v`, `docker volume rm` or `docker system prune --volumes`: they delete GitLab's data.

**Forgotten root password**: `docker exec -it gitlab gitlab-rake "gitlab:password:reset[root]"` (Aditya runs it; never type passwords yourself).

## One-time install on the Mac

1. Skill: copy `skills/gitlab-kanban/` to `~/.claude/skills/gitlab-kanban/`.
2. Commands on PATH:
   ```bash
   mkdir -p ~/.local/bin
   chmod +x ~/.claude/skills/gitlab-kanban/scripts/{gl,run-stories}
   ln -sf ~/.claude/skills/gitlab-kanban/scripts/gl ~/.local/bin/gl
   ln -sf ~/.claude/skills/gitlab-kanban/scripts/run-stories ~/.local/bin/run-stories
   ```
   `~/.local/bin` must be on PATH (`echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc`).
3. Token: GitLab → avatar → Edit profile → Access tokens → scope `api`. Store it in the Keychain (prompts, so it never lands in shell history):
   ```bash
   security add-generic-password -a "$USER" -s gitlab-local-token -w
   ```
4. In `~/.zshrc`:
   ```bash
   export GITLAB_URL="http://127.0.0.1:8929"
   export GITLAB_TOKEN="$(security find-generic-password -a "$USER" -s gitlab-local-token -w 2>/dev/null)"
   ```
5. Git over HTTP: on first push, username `oauth2`, password = the token; the macOS keychain helper remembers it.

Check: `cd` into a project clone and run `gl whoami` then `gl stories`.

## CI variables (Workspace group, masked, not protected)

`SONAR_HOST_URL`, `SONAR_TOKEN`, `GITLAB_REVIEW_TOKEN` (Claude Reviewer bot), `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`, about a year). Never read, print or reveal their values. When the OAuth token expires, reviews fail closed: Aditya runs `claude setup-token` again and replaces the variable.
