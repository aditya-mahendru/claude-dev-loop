#!/usr/bin/env bash
# After Claude edits or writes a file, run the project's pre-commit *fixers* on just that
# file, so pre-commit doesn't fail on formatting later. Same pinned tool versions as CI.
# Only fixers run here (checks like gitleaks run in scripts/check), so it stays fast and one
# broken hook can't stop the others. Hooks not in .pre-commit-config.yaml are skipped.
# Never blocks the edit.
file="$(python3 -c 'import json,sys; print((json.load(sys.stdin).get("tool_input") or {}).get("file_path") or "")' 2>/dev/null)"
[ -n "$file" ] && [ -f "$file" ] || exit 0
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
[ -f .pre-commit-config.yaml ] && command -v pre-commit >/dev/null || exit 0
case "$file" in "$PWD"/*) file="${file#"$PWD"/}" ;; /*) exit 0 ;; esac  # only files in this repo
for hook in ruff ruff-format end-of-file-fixer trailing-whitespace; do
  grep -q "id: $hook\b" .pre-commit-config.yaml && pre-commit run "$hook" --files "$file" >/dev/null 2>&1
done
exit 0
