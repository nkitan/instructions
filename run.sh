#!/usr/bin/env sh
set -e

REPO_ROOT="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_FILE="$REPO_ROOT/podman-compose.yml"

usage() {
  cat <<EOF
Usage: run.sh <command>
Commands:
  init        Run the one-off init container (merge + fetch docs)
  build       Build all images (init, server, gpu)
  up          Start the server stack (requires init or use init separately)
  up-gpu      Start (or build + start) the GPU-enabled server only
  down        Stop and remove containers
  logs        Show logs for all services
  status      Show podman ps for related images
  help        Show this help

Examples:
  ./run.sh init
  ./run.sh build
  ./run.sh up
  ./run.sh up-gpu
EOF
}

if [ "$#" -lt 1 ]; then
  usage
  exit 1
fi

case "$1" in
  init)
    echo "Running init job (merge_sources + fetch_docs)..."
    podman-compose -f "$COMPOSE_FILE" run --rm init
    ;;
  build)
    echo "Building all images..."
    podman-compose -f "$COMPOSE_FILE" build --parallel
    ;;
  up)
    echo "Starting services (init will run first if needed)..."
    podman-compose -f "$COMPOSE_FILE" up -d
    ;;
  up-gpu)
    echo "Starting GPU-enabled service (build if needed)..."
    podman-compose -f "$COMPOSE_FILE" up --build -d mcp_server_gpu
    ;;
  down)
    podman-compose -f "$COMPOSE_FILE" down
    ;;
  logs)
    podman-compose -f "$COMPOSE_FILE" logs -f
    ;;
  status)
    podman ps --filter "ancestor=instructions-mcp-server" --filter "ancestor=instructions-mcp-server-gpu" --all
    ;;
  help|*)
    usage
    ;;
esac
