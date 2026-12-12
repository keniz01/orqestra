#!/usr/bin/env bash
set -euo pipefail

root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root_dir"

command -v rg >/dev/null 2>&1 || {
  printf '%s\n' "ripgrep (rg) is required to run the security baseline check."
  exit 1
}

production_paths=(packages apps)
findings=()

check_forbidden() {
  local description="$1"
  local pattern="$2"
  local matches

  if matches="$(
    rg --hidden --line-number --no-heading \
      --glob '!**/tests/**' \
      --glob '!**/__pycache__/**' \
      --glob '!**/.venv/**' \
      "$pattern" "${production_paths[@]}" 2>/dev/null
  )"; then
    findings+=("$description"$'\n'"$matches")
  fi
}

check_forbidden \
  "Production imports the in-process policy evaluator:" \
  '(^|[[:space:]])(from|import)[[:space:]].*RulePolicyEvaluator'
check_forbidden \
  "Production imports the transitional custom OIDC module:" \
  '(^|[[:space:]])(from|import)[[:space:]].*control_api\.oidc([[:space:]]|$)'
check_forbidden \
  "Production imports a SQLite authority store:" \
  '(^|[[:space:]])(from|import)[[:space:]].*sqlite_(store|ledger|repository|catalog|facts|index)'
check_forbidden \
  "Production code imports sqlite3 (SQLite authority removed in Wave 3-F #73):" \
  '(^|[[:space:]])(from|import)[[:space:]]+sqlite3([[:space:]]|$)'
check_forbidden \
  "Production defines a SQLite or in-memory authority store (Wave 3-F #73):" \
  'class[[:space:]]+(SQLite|InMemory)[A-Za-z]*(Store|Repository|Ledger|Catalog|Index)'
if matches="$(
  rg --hidden --line-number --no-heading \
    --glob '!**/tests/**' --glob '!**/__pycache__/**' \
    'InMemory[A-Za-z]*Store' packages 2>/dev/null
)"; then
  findings+=("Production references an in-memory authority store:"$'\n'"$matches")
fi
check_forbidden \
  "Production contains an in-memory session implementation:" \
  'InMemory(Session|.*Session)|session[[:space:]]*=[[:space:]]*\{\}'
check_forbidden \
  "Production configures a no-op audit sink:" \
  '(audit_sink|audit_callback)[[:space:]]*=[[:space:]]*(None|lambda[^:]*:[[:space:]]*None)'

if ((${#findings[@]} > 0)); then
  printf '%s\n' "Security baseline check failed:"
  printf '\n%s\n' "${findings[@]}"
  exit 1
fi

printf '%s\n' "Security baseline check passed: no forbidden production imports or sinks found."
