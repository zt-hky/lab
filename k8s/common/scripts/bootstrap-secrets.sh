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
mk keycloak-db --from-literal=POSTGRES_USER=keycloak --from-literal=POSTGRES_DB=keycloak --from-literal=POSTGRES_PASSWORD="$(rnd)"
mk keycloak-admin --from-literal=KC_BOOTSTRAP_ADMIN_USERNAME=kcadmin --from-literal=KC_BOOTSTRAP_ADMIN_PASSWORD="$(rnd)"
mk rustfs-oidc --from-literal=RUSTFS_IDENTITY_OPENID_CLIENT_SECRET="$(rnd)"
mk keycloak-initial-user --from-literal=username=kyle --from-literal=email=hongkynguyen156@gmail.com --from-literal=password="$(rnd 24)"
