#!/usr/bin/env bash
set -euo pipefail

: "${WEB01_BACKUP_ARCHIVE:?Set WEB01_BACKUP_ARCHIVE to an encrypted backup archive}"
: "${WEB01_BACKUP_AGE_IDENTITY_FILE:?Set WEB01_BACKUP_AGE_IDENTITY_FILE}"
: "${WEB01_RESTORE_DIR:?Set WEB01_RESTORE_DIR to an empty restore-test directory}"

command -v age >/dev/null 2>&1 || {
  printf 'age is required for restore drills.\n' >&2
  exit 1
}
[[ -d "$WEB01_RESTORE_DIR" ]] || mkdir -m 700 -p "$WEB01_RESTORE_DIR"
if [[ -n "$(find "$WEB01_RESTORE_DIR" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
  printf 'Restore directory must be empty: %s\n' "$WEB01_RESTORE_DIR" >&2
  exit 1
fi

age --decrypt --identity "$WEB01_BACKUP_AGE_IDENTITY_FILE" \
  "$WEB01_BACKUP_ARCHIVE" |
  tar -xzf - -C "$WEB01_RESTORE_DIR"

find "$WEB01_RESTORE_DIR" -name SHA256SUMS -print0 |
  while IFS= read -r -d '' sums; do
    (cd "$(dirname "$sums")" && sha256sum --check "$(basename "$sums")")
  done

printf 'web01 backup restore drill passed: %s\n' "$WEB01_RESTORE_DIR"
