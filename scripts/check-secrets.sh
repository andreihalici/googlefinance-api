#!/usr/bin/env bash
# Block credentials from being committed.
#
#   scripts/check-secrets.sh --staged   files staged for commit (used by the pre-commit hook)
#   scripts/check-secrets.sh --all      every tracked file (used in CI)
#
# Looks for credential files by name (.env, key files) and for credentials
# inside any file (private keys, service account JSON, Google tokens and API
# keys, database URLs with real passwords). A line that is a deliberate
# example can be allowed by adding the comment "secret-scan: allow".
set -euo pipefail

mode="${1:---staged}"
cd "$(git rev-parse --show-toplevel)"

case "$mode" in
  --staged) mapfile -d '' files < <(git diff --cached --name-only -z --diff-filter=ACMR) ;;
  --all)    mapfile -d '' files < <(git ls-files -z) ;;
  *) echo "usage: $0 [--staged|--all]" >&2; exit 2 ;;
esac

# File names that hold credentials. *.example templates are allowed.
bad_name='(^|/)(\.env(\..+)?|service-account[^/]*\.json|credentials[^/]*\.json|token[^/]*\.json|client_secret[^/]*\.json|[^/]+\.(pem|p12|pfx|key))$'

# Credentials inside files.
patterns=(
  '-----BEGIN ([A-Z]+ )?PRIVATE KEY-----'                  # any private key
  '"type"[[:space:]]*:[[:space:]]*"service_account"'       # Google service account key
  '"private_key(_id)?"[[:space:]]*:[[:space:]]*"[^"]+'     # key material in JSON
  '"(refresh_token|client_secret)"[[:space:]]*:[[:space:]]*"[^"]+'  # OAuth credentials
  'AIza[0-9A-Za-z_-]{35}'                                  # Google API key
  'ya29\.[0-9A-Za-z_-]{20,}'                               # Google access token
  'gh[pousr]_[A-Za-z0-9]{30,}'                             # GitHub token
  'AKIA[0-9A-Z]{16}'                                       # AWS access key
  'xox[baprs]-[0-9A-Za-z-]{10,}'                           # Slack token
  'postgres(ql)?://[^:/@[:space:]]+:[^@[:space:]]+@'       # database URL with a password
)
# Placeholder or development-only database passwords that are fine to commit.
allowed_db_password='://[^:/@[:space:]]+:(PASSWORD|password|googlefinance|test|x)@'

content() {
  if [[ "$mode" == --staged ]]; then git show ":$1"; else cat -- "$1"; fi
}

found=0
for file in "${files[@]}"; do
  if [[ "$file" =~ $bad_name && ! "$file" =~ \.example$ ]]; then
    echo "BLOCKED  $file  (credential file; it belongs in .gitignore, not in git)"
    found=1
    continue
  fi
  [[ "$file" == scripts/check-secrets.sh ]] && continue  # this file names the patterns
  text=$(content "$file" 2>/dev/null | grep -Iv 'secret-scan: allow' || true)
  [[ -z "$text" ]] && continue
  for pattern in "${patterns[@]}"; do
    matches=$(grep -nE -- "$pattern" <<<"$text" | grep -vE -- "$allowed_db_password" || true)
    if [[ -n "$matches" ]]; then
      while IFS= read -r match; do
        echo "BLOCKED  $file:${match%%:*}  (looks like a credential: $pattern)"
      done <<<"$matches"
      found=1
    fi
  done
done

if (( found )); then
  cat >&2 <<'EOF'

Credentials must not be committed. Remove them from the commit (git restore --staged <file>),
keep them in .env or service-account.json (both git-ignored), and try again.
If a match is a deliberate example, add the comment "secret-scan: allow" to that line.
EOF
  exit 1
fi
echo "check-secrets: no credentials found (${#files[@]} files checked)"
