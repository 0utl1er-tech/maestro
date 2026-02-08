#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
K8S_DIR="$PROJECT_ROOT/k8s"

log() { echo "[cleanup] $*"; }

log "Deleting all deployments in ai-agents namespace..."
kubectl -n ai-agents delete deployment --all --ignore-not-found

log "Deleting services..."
kubectl -n ai-agents delete service --all --ignore-not-found

log "Deleting secrets..."
kubectl -n ai-agents delete secret claude-credentials discord-credentials --ignore-not-found

read -rp "Delete shared volume (PVC)? This will erase all shared data. [y/N]: " confirm
if [[ "$confirm" =~ ^[Yy]$ ]]; then
    log "Deleting PVC..."
    kubectl -n ai-agents delete pvc shared-workspace --ignore-not-found
fi

read -rp "Delete namespace? [y/N]: " confirm_ns
if [[ "$confirm_ns" =~ ^[Yy]$ ]]; then
    log "Deleting namespace..."
    kubectl delete namespace ai-agents --ignore-not-found
fi

log "Cleanup complete."
