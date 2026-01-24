#!/usr/bin/env sh
set -e

REPO_ROOT="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_FILE="$REPO_ROOT/podman-compose.yml"

usage() {
  cat <<EOF
Usage: run.sh <command>
Commands:
  init             Run the one-off init container (merge + fetch docs)
  init-check       Verify init preconditions (llm-docs and libraries.json writability)
  init-fix-perms    Fix permissions for init (chown llm-docs and libraries.json)
                   Usage: ./run.sh init-fix-perms [UID:GID]
  build            Build all images (init, server, gpu)
  up               Start the server stack (requires init or use init separately)
  up-gpu           Start (or build + start) the GPU-enabled server only
  down             Stop and remove containers
  logs             Show logs for all services
  status           Show podman ps for related images
  help             Show this help

Examples:
  ./run.sh init
  ./run.sh init-check
  ./run.sh init-fix-perms
  ./run.sh init-fix-perms 10001:10001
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
    echo "Building init image and running init job (merge_sources + fetch_docs)..."
    # Build the init image to ensure latest entrypoint/code is used
    podman-compose -f "$COMPOSE_FILE" build init

    # Run a quick init-check to surface permission issues before running
    $0 init-check || {
      echo "Init-check failed. Fix permissions (see README) and re-run." >&2
      exit 2
    }

    podman-compose -f "$COMPOSE_FILE" run --rm init
    ;;
  init-check)
    echo "Verifying permissions for init (llm-docs and libraries.json)..."
    # Check llm-docs exists and is writable
    if [ ! -d "./llm-docs" ]; then
      echo "ERROR: ./llm-docs not found in repo root" >&2
      exit 2
    fi
    if [ ! -w "./llm-docs" ]; then
      echo "ERROR: ./llm-docs is not writable by current user. Consider: sudo chown -R 10001:10001 ./llm-docs or set ACLs." >&2
      exit 2
    fi
    # Check libraries.json
    if [ ! -e "./libraries.json" ]; then
      echo "Creating ./libraries.json (empty)"
      touch ./libraries.json
    fi
    if [ ! -w "./libraries.json" ]; then
      echo "ERROR: ./libraries.json is not writable by current user. Consider: sudo chown 10001:10001 ./libraries.json or set ACLs." >&2
      exit 2
    fi
    echo "OK: init-check passed (./llm-docs and ./libraries.json writable)."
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
  init-fix-perms)
    TARGET="$2"
    if [ -z "$TARGET" ]; then
      TARGET="$(id -u):$(id -g)"
    fi
    echo "Fixing ownership of ./llm-docs and ./libraries.json to $TARGET"
    # Use sudo to perform chown (will prompt for password if needed)
    if ! sudo chown -R "$TARGET" ./llm-docs; then
      echo "Failed to chown ./llm-docs; ensure you have sudo privileges." >&2
      exit 2
    fi
    if ! sudo chown "$TARGET" ./libraries.json; then
      echo "Failed to chown ./libraries.json; ensure you have sudo privileges." >&2
      exit 2
    fi
    echo "Normalizing permissions: directories 0755, files 0644"
    sudo find ./llm-docs -type d -exec chmod 0755 {} +
    sudo find ./llm-docs -type f -exec chmod 0644 {} +
    echo "Done. Run './run.sh init-check' to verify and then './run.sh init'."
    ;;
  help|*)
    usage
    ;;
esac
