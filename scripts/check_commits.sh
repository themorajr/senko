#!/usr/bin/env bash
# Fail if any commit in RANGE carries AI attribution or an unexpected author/committer.
# Usage: scripts/check_commits.sh <base>..<head>
set -euo pipefail

range="${1:?usage: check_commits.sh <base>..<head>}"

allowed_emails=(
  "42457039+themorajr@users.noreply.github.com"
  "noreply@github.com"  # GitHub web-flow committer for merges made on github.com
)

is_allowed() {
  local email="$1" a
  for a in "${allowed_emails[@]}"; do
    [[ "$email" == "$a" ]] && return 0
  done
  # GitHub App bots such as dependabot[bot]
  [[ "$email" =~ ^[0-9]+\+[a-z0-9-]+\[bot\]@users\.noreply\.github\.com$ ]] && return 0
  return 1
}

shas=$(git rev-list --no-merges "$range")

fail=0
while IFS= read -r sha; do
  [[ -z "$sha" ]] && continue
  author_email=$(git log -1 --format='%ae' "$sha")
  committer_email=$(git log -1 --format='%ce' "$sha")
  names=$(git log -1 --format='%an%n%cn' "$sha")
  message=$(git log -1 --format='%B' "$sha")
  short=$(git log -1 --format='%h %s' "$sha")

  if ! is_allowed "$author_email"; then
    echo "::error::$short: author email '$author_email' is not allowed"
    fail=1
  fi
  if ! is_allowed "$committer_email"; then
    echo "::error::$short: committer email '$committer_email' is not allowed"
    fail=1
  fi
  if grep -qiE 'claude|anthropic' <<<"$names"; then
    echo "::error::$short: author or committer name mentions Claude/Anthropic"
    fail=1
  fi
  if grep -qiE '^(co-authored-by|claude-session):|^[a-z-]+:.*@anthropic\.com|generated with \[?claude code' <<<"$message"; then
    echo "::error::$short: commit message has a co-author or AI attribution trailer:"
    grep -iE '^(co-authored-by|claude-session):|^[a-z-]+:.*@anthropic\.com|generated with \[?claude code' <<<"$message" | sed 's/^/    /'
    fail=1
  fi
done <<<"$shas"

if [[ "$fail" -ne 0 ]]; then
  echo "Commit check failed. Rewrite the commits above (git commit --amend / git rebase -i) and drop the trailers."
  exit 1
fi
echo "Commit check passed for $range"
