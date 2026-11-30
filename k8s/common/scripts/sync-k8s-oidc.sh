#!/usr/bin/env bash
# Publish the API server's discovery document and JWKS as ConfigMap k8s-oidc (served by Deployment k8s-oidc).
# jwks_uri is rewritten to the in-cluster nginx; `issuer` stays what the API server puts in ServiceAccount tokens.
set -euo pipefail
disc=$(kubectl get --raw /.well-known/openid-configuration | jq -c '.jwks_uri = "http://k8s-oidc.common.svc.cluster.local/openid/v1/jwks"')
jwks=$(kubectl get --raw /openid/v1/jwks)
kubectl -n common create configmap k8s-oidc --from-literal=openid-configuration="$disc" --from-literal=jwks="$jwks" \
  --dry-run=client -o yaml | kubectl apply -f -
echo "$disc" | jq .issuer
