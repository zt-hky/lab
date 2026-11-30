#!/usr/bin/env bash
# Idempotent: one role + database per service on the shared Postgres (common/postgres-0). Passwords live in Secrets
# `<service>-db` (key password), created once and reused. Usage: ./apply.sh casdoor [more services...]
set -euo pipefail
for svc in "$@"; do
  if kubectl -n common get secret "$svc-db" >/dev/null 2>&1; then
    pw=$(kubectl -n common get secret "$svc-db" -o jsonpath='{.data.password}' | base64 -d)
  else
    pw=$(openssl rand -base64 33 | tr -d '/+=\n' | cut -c1-32)
    kubectl -n common create secret generic "$svc-db" --from-literal=user="$svc" --from-literal=database="$svc" --from-literal=password="$pw" >/dev/null
  fi
  kubectl -n common exec postgres-0 -- psql -U postgres -v ON_ERROR_STOP=1 -q \
    -c "DO \$\$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='$svc') THEN CREATE ROLE $svc LOGIN; END IF; END \$\$;" \
    -c "ALTER ROLE $svc WITH LOGIN PASSWORD '$pw' NOSUPERUSER NOCREATEDB NOCREATEROLE"
  kubectl -n common exec postgres-0 -- psql -U postgres -tAc "SELECT 1 FROM pg_database WHERE datname='$svc'" | grep -q 1 \
    || kubectl -n common exec postgres-0 -- psql -U postgres -q -c "CREATE DATABASE $svc OWNER $svc"
  echo "$svc: role and database ready (Secret common/$svc-db)"
done
