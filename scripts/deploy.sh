#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
K8S_DIR="$PROJECT_ROOT/k8s"

log() { echo "[deploy] $*"; }

# Check for secrets file
if [[ ! -f "$K8S_DIR/secrets.yaml" ]]; then
    log "ERROR: k8s/secrets.yaml not found."
    log "Copy k8s/secrets.yaml.example to k8s/secrets.yaml and fill in actual values."
    exit 1
fi

log "Creating namespace..."
kubectl apply -f "$K8S_DIR/namespace.yaml"

log "Applying secrets..."
kubectl apply -f "$K8S_DIR/secrets.yaml"

log "Creating shared volume..."
kubectl apply -f "$K8S_DIR/pvc.yaml"

log "Deploying Redis..."
kubectl apply -f "$K8S_DIR/redis.yaml"

log "Waiting for Redis to be ready..."
kubectl -n ai-agents rollout status deployment/redis --timeout=60s

log "Deploying Manager..."
kubectl apply -f "$K8S_DIR/manager.yaml"

log "Deploying Coders..."
kubectl apply -f "$K8S_DIR/coder.yaml"

log "Deploying Reviewer..."
kubectl apply -f "$K8S_DIR/reviewer.yaml"

log "Deploying Docs agent..."
kubectl apply -f "$K8S_DIR/docs.yaml"

log "Deploying Discord Notifier..."
kubectl apply -f "$K8S_DIR/discord-notifier.yaml"

log "Waiting for all deployments to be ready..."
for deploy in manager coder-1 coder-2 reviewer docs discord-notifier; do
    kubectl -n ai-agents rollout status "deployment/${deploy}" --timeout=120s || \
        log "WARNING: ${deploy} not ready within timeout"
done

log "Deployment complete."
log ""
kubectl -n ai-agents get pods
