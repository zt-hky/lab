#!/usr/bin/env bash
# Create the random secrets of the common namespace once (never overwrites an existing one).
set -euo pipefail
rnd() { openssl rand -base64 48 | tr -d '/+=\n' | cut -c1-"${1:-40}"; }
mk() { # name key=value...
  local name=$1; shift
  if kubectl -n common get secret "$name" >/dev/null 2>&1; then echo "exists: $name"; return; fi
  kubectl -n common create secret generic "$name" "$@" >/dev/null && echo "created: $name"
}
mk rustfs-root --from-literal=RUSTFS_ACCESS_KEY=rustfs-root --from-literal=RUSTFS_SECRET_KEY="$(rnd)"
mk casdoor-env --from-literal=initAdminPassword="$(rnd 32)"
mk postgres-admin --from-literal=POSTGRES_PASSWORD="$(rnd 40)"
mk dbx-admin --from-literal=DBX_PASSWORD="$(rnd 32)"
# dbx-readers (POSTGRES_READER_PASSWORD, role dbx_reader in dms/db and noti/postgres) is created together with those roles, see dbx/README.md
