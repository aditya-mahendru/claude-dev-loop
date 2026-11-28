# Raw GitLab API (only when gl can't do it)

Each Bash call is a fresh shell. Send the token only as a header, build JSON with `jq -n`, and pipe responses through `jq` to keep output small.

```bash
P=workspace%2Fsandbox     # URL-encoded project path
curl -sS -H "PRIVATE-TOKEN: $GITLAB_TOKEN" "$GITLAB_URL/api/v4/projects/$P/issues?state=opened" | jq -c '.[] | {iid, title, labels}'

jq -n --arg t "Title" '{title: $t}' |
curl -sS -X PUT -H "PRIVATE-TOKEN: $GITLAB_TOKEN" -H "Content-Type: application/json" \
  --data @- "$GITLAB_URL/api/v4/projects/$P/issues/12" | jq -c '{iid, title}'
```

Useful endpoints (all under `/api/v4`):

| What | Call |
|---|---|
| Create project | `POST /projects` `{name, path, namespace_id: 3, initialize_with_readme: true, visibility: "private"}` |
| Project settings | `PUT /projects/:id` |
| Milestone (sprint) | `POST /projects/:id/milestones` `{title, start_date, due_date}` |
| Start an MR pipeline | `POST /projects/:id/merge_requests/:iid/pipelines` |
| Job log | `GET /projects/:id/jobs/:job_id/trace` (pipe through `tail -60`) |
| Group variables | `GET /groups/3/variables` (keys only; never print values) |

**Label gotcha:** when changing status with `remove_labels` and `add_labels` in one call, the target label must not be in `remove_labels`: GitLab applies the removal after the addition, so the card ends up with no status. (`gl story move` already handles this.)
