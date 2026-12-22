#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

: "${WEB01_ENV_FILE:=$repo_root/.web01/web01.env}"
[[ -r "$WEB01_ENV_FILE" ]] || {
  printf 'Missing web01 environment file: %s\n' "$WEB01_ENV_FILE" >&2
  exit 1
}
while IFS= read -r line; do
  if [[ "$line" =~ ^([A-Z][A-Z0-9_]*)=(.*)$ ]]; then
    name="${BASH_REMATCH[1]}"
    if [[ -z "${!name+x}" ]]; then
      export "$name=${BASH_REMATCH[2]}"
    fi
  fi
done <"$WEB01_ENV_FILE"

: "${WEB01_BACKUP_DIR:?Set WEB01_BACKUP_DIR to a local staging directory}"
: "${WEB01_BACKUP_S3_URI:?Set WEB01_BACKUP_S3_URI to an off-host immutable bucket URI}"
: "${WEB01_BACKUP_RETENTION_DAYS:=30}"
: "${WEB01_COMPOSE_PROJECT:=orqestra-web01}"

command -v age >/dev/null 2>&1 || {
  printf 'age is required for encrypted backups.\n' >&2
  exit 1
}
: "${WEB01_BACKUP_AGE_RECIPIENT:?Set WEB01_BACKUP_AGE_RECIPIENT}"

mkdir -p "$WEB01_BACKUP_DIR"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
work_dir="$WEB01_BACKUP_DIR/$stamp"
mkdir -m 700 "$work_dir"
trap 'rm -rf "$work_dir"' EXIT

compose=(
  docker compose
  --project-name "$WEB01_COMPOSE_PROJECT"
  --env-file "$WEB01_ENV_FILE"
  -f docker-compose.yml
  -f docker-compose.keycloak.yml
  -f docker-compose.wave2-temporal.yml
  -f docker-compose.wave2-temporal-mtls.yml
  -f docker-compose.wave2-presidio.yml
  -f docker-compose.wave2-openmetadata.yml
  -f docker-compose.wave2-worm.yml
  -f docker-compose.web01.yml
)
pg_dump_file="$work_dir/control.sql"
"${compose[@]}" exec -T postgres pg_dump -U "${POSTGRES_USER:-orqestra}" \
  -d "${POSTGRES_DB:-orqestra}" --format=custom >"$pg_dump_file"

if "${compose[@]}" ps --services --filter status=running | grep -qx temporal-postgres; then
  "${compose[@]}" exec -T temporal-postgres pg_dump -U "${TEMPORAL_DB_USER:-temporal}" \
    -d "${TEMPORAL_DB_NAME:-temporal}" --format=custom >"$work_dir/temporal.sql"
fi

bao_snapshot="$work_dir/openbao.snap"
"${compose[@]}" exec -T openbao bao operator raft snapshot save \
  /tmp/openbao.snap
"${compose[@]}" cp openbao:/tmp/openbao.snap "$bao_snapshot"
"${compose[@]}" exec -T openbao rm -f /tmp/openbao.snap
[[ -s "$bao_snapshot" ]] || {
  printf 'OpenBao snapshot is empty; refusing to publish the backup.\n' >&2
  exit 1
}

(
  cd "$work_dir"
  for file in control.sql temporal.sql openbao.snap; do
    [[ -f "$file" ]] && sha256sum "$file"
  done
) >"$work_dir/SHA256SUMS"
tar -C "$WEB01_BACKUP_DIR" -czf - "$stamp" |
  age --encrypt --recipient "$WEB01_BACKUP_AGE_RECIPIENT" \
  >"$WEB01_BACKUP_DIR/$stamp.tar.gz.age"

rm -rf "$work_dir"
if ! command -v aws >/dev/null 2>&1; then
  printf 'aws CLI is required to upload the encrypted backup to the immutable destination.\n' >&2
  exit 1
fi
s3_path="${WEB01_BACKUP_S3_URI#s3://}"
bucket="${s3_path%%/*}"
prefix="${s3_path#*/}"
if [[ "$prefix" == "$s3_path" ]]; then
  prefix=""
fi
key="${prefix:+$prefix/}$stamp.tar.gz.age"
retain_until="$(date -u -d "+${WEB01_BACKUP_RETENTION_DAYS} days" +%Y-%m-%dT%H:%M:%SZ)"
aws s3api put-object \
  --bucket "$bucket" \
  --key "$key" \
  --body "$WEB01_BACKUP_DIR/$stamp.tar.gz.age" \
  --server-side-encryption AES256 \
  --object-lock-mode COMPLIANCE \
  --object-lock-retain-until-date "$retain_until" >/dev/null

printf 'web01 encrypted backup uploaded: %s/%s.tar.gz.age\n' \
  "$WEB01_BACKUP_S3_URI" "$stamp"
