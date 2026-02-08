#!/usr/bin/env bash
# Local runner for the Maestro multi-agent system.
# Starts Redis (Docker), Manager, Coder, Reviewer, and Discord bot as background processes.
#
# Usage:
#   ./scripts/run_local.sh                  # start all
#   ./scripts/run_local.sh --stop           # stop all
#   ./scripts/run_local.sh --discord-only   # start only Discord bot (assumes Redis running)

set -euo pipefail
cd "$(dirname "$0")/.."

PROJECT_ROOT="$(pwd)"
IMAGES_DIR="$PROJECT_ROOT/images"
VENV="$PROJECT_ROOT/.venv"
PID_DIR="$PROJECT_ROOT/.pids"
LOG_DIR="$PROJECT_ROOT/.logs"
PYTHON="$VENV/bin/python"

# Shared library path so `from shared.xxx import ...` works
export PYTHONPATH="$IMAGES_DIR/base:${PYTHONPATH:-}"

# Redis
export REDIS_HOST="${REDIS_HOST:-localhost}"

# Discord (set these in env or .env file)
export DISCORD_BOT_TOKEN="${DISCORD_BOT_TOKEN:-}"
export DISCORD_GUILD_ID="${DISCORD_GUILD_ID:-0}"

mkdir -p "$PID_DIR" "$LOG_DIR"

stop_all() {
    echo "Stopping all Maestro processes..."
    for pidfile in "$PID_DIR"/*.pid; do
        [ -f "$pidfile" ] || continue
        pid=$(cat "$pidfile")
        name=$(basename "$pidfile" .pid)
        if kill -0 "$pid" 2>/dev/null; then
            echo "  Stopping $name (PID $pid)..."
            kill "$pid" 2>/dev/null || true
        fi
        rm -f "$pidfile"
    done
    echo "All processes stopped."
}

start_component() {
    local name="$1"
    local module="$2"
    shift 2
    local env_vars=("$@")

    echo "  Starting $name..."
    (
        for var in "${env_vars[@]}"; do
            export "$var"
        done
        exec "$PYTHON" -m "$module" >> "$LOG_DIR/$name.log" 2>&1
    ) &
    local pid=$!
    echo "$pid" > "$PID_DIR/$name.pid"
    echo "    $name started (PID $pid) -> $LOG_DIR/$name.log"
}

case "${1:-start}" in
    --stop|stop)
        stop_all
        exit 0
        ;;
    --discord-only)
        echo "Starting Discord bot only..."
        start_component "discord" "images.discord.src.main" "WORKER_ID=discord"
        echo ""
        echo "Discord bot started. Logs: tail -f $LOG_DIR/discord.log"
        exit 0
        ;;
esac

# --- Start Everything ---
echo "=== Maestro Local Runner ==="
echo ""

# 1. Ensure Redis is running
if docker ps --format '{{.Names}}' 2>/dev/null | grep -q maestro-redis; then
    echo "Redis already running."
else
    echo "Starting Redis..."
    docker run -d --name maestro-redis -p 6379:6379 redis:7-alpine 2>/dev/null || \
        docker start maestro-redis 2>/dev/null
    sleep 1
fi

# Quick Redis connectivity check
if ! "$PYTHON" -c "import redis; r=redis.Redis(); r.ping()" 2>/dev/null; then
    echo "ERROR: Cannot connect to Redis on localhost:6379"
    exit 1
fi
echo "Redis OK."
echo ""

# 2. Stop any existing processes
stop_all 2>/dev/null || true
echo ""

# 3. Create shared workspace
mkdir -p /tmp/maestro-shared/code
export SHARED_DIR="/tmp/maestro-shared"

# 4. Start agents
echo "Starting agents..."

# Manager
start_component "manager" "images.manager.src.main" "WORKER_ID=manager"

# Coder-1
start_component "coder-1" "images.coder.src.main" "WORKER_ID=coder-1"

# Reviewer
start_component "reviewer" "images.reviewer.src.main" "WORKER_ID=reviewer"

# Discord bot
if [ -n "$DISCORD_BOT_TOKEN" ]; then
    start_component "discord" "images.discord.src.main" "WORKER_ID=discord"
else
    echo "  SKIP Discord bot (DISCORD_BOT_TOKEN not set)"
fi

echo ""
echo "=== All components started ==="
echo ""
echo "View logs:"
echo "  tail -f $LOG_DIR/manager.log"
echo "  tail -f $LOG_DIR/coder-1.log"
echo "  tail -f $LOG_DIR/reviewer.log"
echo "  tail -f $LOG_DIR/discord.log"
echo ""
echo "Stop all:"
echo "  ./scripts/run_local.sh --stop"
echo ""
