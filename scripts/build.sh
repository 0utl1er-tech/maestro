#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
IMAGES_DIR="$PROJECT_ROOT/images"

REGISTRY="${REGISTRY:-}"  # e.g. "ghcr.io/0utl1er-tech" or empty for local
TAG="${TAG:-latest}"

log() { echo "[build] $*"; }

# Build base image first
log "Building base image..."
docker build -t "ai-agent-base:${TAG}" "$IMAGES_DIR/base"

# Build all agent images
for agent in manager coder reviewer docs discord; do
    image_name="ai-agent-${agent}"
    log "Building ${image_name}:${TAG}..."
    docker build -t "${image_name}:${TAG}" "$IMAGES_DIR/$agent"

    if [[ -n "$REGISTRY" ]]; then
        full_tag="${REGISTRY}/${image_name}:${TAG}"
        log "Tagging ${full_tag}..."
        docker tag "${image_name}:${TAG}" "$full_tag"
        log "Pushing ${full_tag}..."
        docker push "$full_tag"
    fi
done

log "All images built successfully."
