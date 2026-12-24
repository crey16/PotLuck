#!/usr/bin/env bash
# Create the Secrets the local overlay references, with RANDOM throwaway
# values generated on the spot. Nothing here is a real credential and nothing
# is written to disk or to git.
#
#   potluck-local-postgres  POSTGRES_PASSWORD           (the throwaway DB)
#   potluck-api             DATABASE_URL, METRICS_TOKEN (points at that DB)
#
# potluck-web (SUPABASE_SERVICE_ROLE_KEY) is optional and deliberately not
# created: there is no Supabase project behind the local cluster.
#
# Idempotent: re-running replaces the values (pods pick them up on restart).
set -euo pipefail

NS=potluck
ctx="$(kubectl config current-context)"
case "$ctx" in
  k3d-*|kind-*|docker-desktop|minikube) ;;
  *) echo "refusing: current context '$ctx' does not look like a local cluster" >&2; exit 1 ;;
esac

kubectl get namespace "$NS" >/dev/null 2>&1 || kubectl create namespace "$NS"

pg_password="$(openssl rand -hex 24)"
metrics_token="$(openssl rand -hex 32)"

kubectl -n "$NS" create secret generic potluck-local-postgres \
  --from-literal=POSTGRES_PASSWORD="$pg_password" \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl -n "$NS" create secret generic potluck-api \
  --from-literal=DATABASE_URL="postgresql://potluck:${pg_password}@postgres:5432/potluck" \
  --from-literal=METRICS_TOKEN="$metrics_token" \
  --dry-run=client -o yaml | kubectl apply -f -

echo "Secrets created in namespace $NS. Read the metrics token back with:"
echo "  kubectl -n $NS get secret potluck-api -o jsonpath='{.data.METRICS_TOKEN}' | base64 -d"
