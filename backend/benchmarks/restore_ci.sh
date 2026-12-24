#!/usr/bin/env bash
# Only disposable CI PostgreSQL container. Never connects to configured remote DB.
set -euo pipefail
container="${1:?CI service container id required}"
[[ "$container" =~ ^[a-f0-9]{12,64}$ ]] || exit 2
db=safesphere_ai
user=safesphere_ci
target=safesphere_restore_ci
query() { docker exec "$container" psql -X -qAt -v ON_ERROR_STOP=1 -U "$user" -d "$1" -c "$2"; }
[[ "$(query "$db" 'SELECT current_database()')" == "$db" ]]
[[ "$(query "$db" 'SELECT current_user')" == "$user" ]]
# Synthetic source data already created by CI integration tests.
fingerprint="SELECT (SELECT version_num FROM alembic_version), (SELECT count(*) FROM workspaces), (SELECT count(*) FROM comment_versions), (SELECT count(*) FROM ai_cost_events), (SELECT count(*) FROM billing_provider_receipts), (SELECT count(*) FROM report_versions), (SELECT count(*) FROM outbox_events)"
expected="$(query "$db" "$fingerprint")"
started=$(date +%s)
docker exec "$container" pg_dump -U "$user" -d "$db" -Fc -f /tmp/safesphere-ci-backup.dump
docker exec "$container" createdb -U "$user" "$target"
trap 'docker exec "$container" dropdb -U "$user" --if-exists "$target"; docker exec "$container" rm -f /tmp/safesphere-ci-backup.dump' EXIT
docker exec "$container" pg_restore -U "$user" -d "$target" --exit-on-error --no-owner /tmp/safesphere-ci-backup.dump
actual="$(query "$target" "$fingerprint")"
[[ "$actual" == "$expected" ]]
[[ "$(query "$target" "SELECT count(*) FROM pg_constraint WHERE NOT convalidated")" == "$(query "$db" "SELECT count(*) FROM pg_constraint WHERE NOT convalidated")" ]]
printf 'Disposable PostgreSQL dump/restore verified, elapsed_seconds=%s; no production RPO/RTO claim\n' "$(( $(date +%s)-started ))"
