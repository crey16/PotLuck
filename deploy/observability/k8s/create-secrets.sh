#!/usr/bin/env bash
# Create the one Secret the observability stack needs that the app does not
# already have: Grafana's admin password, RANDOM and generated on the spot.
# Nothing is written to disk or to git.
#
#   potluck-grafana  admin-password
#
# Prometheus needs no Secret of its own: it mounts METRICS_TOKEN from the
# app's `potluck-api` Secret (deploy/k8s/overlays/local/create-secrets.sh, or
# the hand-made one on a cloud cluster), so there is only ever one copy.
#
# Idempotent: re-running replaces the password (restart Grafana to pick it up).
set -euo pipefail

NS=potluck
ctx="$(kubectl config current-context)"
case "$ctx" in
  k3d-*|kind-*|docker-desktop|minikube) ;;
  *) echo "refusing: current context '$ctx' does not look like a local cluster" >&2; exit 1 ;;
esac

kubectl get namespace "$NS" >/dev/null 2>&1 || {
  echo "namespace $NS does not exist: apply deploy/k8s/overlays/local first" >&2; exit 1; }
kubectl -n "$NS" get secret potluck-api >/dev/null 2>&1 || {
  echo "secret potluck-api is missing: run deploy/k8s/overlays/local/create-secrets.sh first" >&2; exit 1; }

kubectl -n "$NS" create secret generic potluck-grafana \
  --from-literal=admin-password="$(openssl rand -hex 16)" \
  --dry-run=client -o yaml | kubectl apply -f -

echo "Grafana admin password (user: admin):"
echo "  kubectl -n $NS get secret potluck-grafana -o jsonpath='{.data.admin-password}' | base64 -d"
