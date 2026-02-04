#!/usr/bin/env sh
set -e

REPO_ROOT="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_FILE="$REPO_ROOT/podman-compose.yml"

# Default ports
DEFAULT_PORT=8000
REDIS_PORT=6379

usage() {
  cat <<EOF
Usage: run.sh <command>

Commands:
  # === Setup & Initialization ===
  init             Run the one-off init container (merge + fetch docs)
  init-check       Verify init preconditions (llm-docs and libraries.json writability)
  init-fix-perms   Fix permissions for init (chown llm-docs and libraries.json)
                   Usage: ./run.sh init-fix-perms [UID:GID]
  build            Build all images (init, server, gpu, cpu)

  # === Running Services ===
  up               Start all services (Redis + server, requires init first)
  up-cpu           Start CPU-only server (no CUDA deps)
  up-gpu           Start GPU-enabled server
  down             Stop and remove containers
  logs             Show logs for all services

  # === Development ===
  dev              Run server locally with hot-reload (no container)
  reindex          Rebuild the skills search index

  # === Information ===
  status           Show container status
  docs             Open Swagger API documentation in browser
  help             Show this help

Swagger API Documentation:
  After starting the server, access the interactive API docs at:
  - Swagger UI:  http://localhost:8000/docs
  - ReDoc:       http://localhost:8000/redoc
  - OpenAPI:     http://localhost:8000/openapi.json

Skills API Endpoints:
  POST /skills/search      - Semantic search over skills
  GET  /skills             - List/browse indexed skills
  POST /skills/generate    - Generate new skill with AI
  POST /skills/convert     - Convert skill between platforms
  POST /skills/validate    - Validate skill content

Examples:
  ./run.sh init              # Initialize docs (first time setup)
  ./run.sh up-cpu            # Start CPU server with Redis
  ./run.sh dev               # Run locally for development
  ./run.sh docs              # Open API documentation
  ./run.sh reindex           # Rebuild skills index
EOF
}

ensure_dirs() {
  # Ensure required directories exist
  mkdir -p "$REPO_ROOT/mcp_server/logs"
  mkdir -p "$REPO_ROOT/mcp_server/.vector_store"
  touch "$REPO_ROOT/mcp_server/libraries.db" 2>/dev/null || true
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
    "$REPO_ROOT/run.sh" init-check || {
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
    # Check skills-repos exists
    if [ ! -d "./skills-repos" ]; then
      echo "WARNING: ./skills-repos not found. Skill indexing will have no data." >&2
    fi
    echo "OK: init-check passed (./llm-docs and ./libraries.json writable)."
    ;;
  build)
    echo "Building all images..."
    ensure_dirs
    podman-compose -f "$COMPOSE_FILE" build --parallel
    ;;
  up)
    echo "Starting services (Redis + server)..."
    ensure_dirs
    podman-compose -f "$COMPOSE_FILE" up -d redis mcp_server
    echo ""
    echo "Services started!"
    echo "  API:         http://localhost:$DEFAULT_PORT"
    echo "  Swagger UI:  http://localhost:$DEFAULT_PORT/docs"
    echo "  Redis:       localhost:$REDIS_PORT"
    ;;
  up-gpu)
    echo "Starting GPU-enabled service with Redis..."
    ensure_dirs
    podman-compose -f "$COMPOSE_FILE" up --build -d redis mcp_server_gpu
    echo ""
    echo "GPU server started!"
    echo "  API:         http://localhost:8001"
    echo "  Swagger UI:  http://localhost:8001/docs"
    ;;
  up-cpu)
    echo "Starting CPU-only service with Redis..."
    ensure_dirs
    podman-compose -f "$COMPOSE_FILE" up --build -d redis mcp_server_cpu
    echo ""
    echo "CPU server started!"
    echo "  API:         http://localhost:8002"
    echo "  Swagger UI:  http://localhost:8002/docs"
    ;;
  down)
    podman-compose -f "$COMPOSE_FILE" down
    ;;
  logs)
    shift
    SERVICES="${*:-}"
    if [ -z "$SERVICES" ]; then
      podman-compose -f "$COMPOSE_FILE" logs -f
    else
      podman-compose -f "$COMPOSE_FILE" logs -f $SERVICES
    fi
    ;;
  status)
    echo "=== Container Status ==="
    podman ps --filter "name=instructions" --all --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
    echo ""
    echo "=== Health Check ==="
    curl -s "http://localhost:$DEFAULT_PORT/health" 2>/dev/null | python3 -m json.tool 2>/dev/null || echo "Server not responding on port $DEFAULT_PORT"
    ;;
  dev)
    echo "Starting development server with hot-reload..."
    ensure_dirs
    
    # Check if Redis is running
    if ! nc -z localhost $REDIS_PORT 2>/dev/null; then
      echo "Starting Redis container..."
      podman-compose -f "$COMPOSE_FILE" up -d redis
      sleep 2
    fi
    
    cd "$REPO_ROOT"
    
    # Set environment for local development
    export REDIS_URL="redis://localhost:6379/0"
    export REDIS_ENABLED=true
    export OLLAMA_URL="http://localhost:11434"
    export OLLAMA_MODEL="deepseek-r1:8b"
    export LOG_LEVEL="DEBUG"
    export LOG_TO_FILE=true
    
    echo ""
    echo "Environment:"
    echo "  REDIS_URL:    $REDIS_URL"
    echo "  OLLAMA_URL:   $OLLAMA_URL"
    echo "  OLLAMA_MODEL: $OLLAMA_MODEL"
    echo ""
    echo "Starting uvicorn..."
    echo "  API:         http://localhost:$DEFAULT_PORT"
    echo "  Swagger UI:  http://localhost:$DEFAULT_PORT/docs"
    echo ""
    
    python3 -m uvicorn mcp_server.main:app --host 0.0.0.0 --port $DEFAULT_PORT --reload
    ;;
  reindex)
    echo "Rebuilding skills search index..."
    PORT="${2:-$DEFAULT_PORT}"
    
    curl -X POST "http://localhost:$PORT/skills/admin/reindex?force=true&wait=true" \
      -H "Content-Type: application/json" | python3 -m json.tool
    ;;
  docs)
    PORT="${2:-$DEFAULT_PORT}"
    URL="http://localhost:$PORT/docs"
    echo "Opening Swagger UI: $URL"
    
    # Try to open in browser (cross-platform)
    if command -v xdg-open >/dev/null 2>&1; then
      xdg-open "$URL"
    elif command -v open >/dev/null 2>&1; then
      open "$URL"
    elif command -v start >/dev/null 2>&1; then
      start "$URL"
    else
      echo "Could not detect browser opener. Please open manually: $URL"
    fi
    ;;
  init-fix-perms)
    TARGET="$2"
    if [ -z "$TARGET" ]; then
      TARGET="$(id -u):$(id -g)"
    fi
    echo "Fixing ownership of ./llm-docs, ./libraries.json, ./mcp_server/logs to $TARGET"
    
    # Ensure dirs exist
    ensure_dirs
    
    # Use sudo to perform chown (will prompt for password if needed)
    if ! sudo chown -R "$TARGET" ./llm-docs; then
      echo "Failed to chown ./llm-docs; ensure you have sudo privileges." >&2
      exit 2
    fi
    if ! sudo chown "$TARGET" ./libraries.json; then
      echo "Failed to chown ./libraries.json; ensure you have sudo privileges." >&2
      exit 2
    fi
    if ! sudo chown -R "$TARGET" ./mcp_server/logs; then
      echo "Failed to chown ./mcp_server/logs; ensure you have sudo privileges." >&2
      exit 2
    fi
    if ! sudo chown -R "$TARGET" ./mcp_server/.vector_store; then
      echo "Failed to chown ./mcp_server/.vector_store; ensure you have sudo privileges." >&2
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
