#!/bin/sh
set -e

# Optionally fetch docs on startup if requested
if [ "${FETCH_DOCS:-false}" = "true" ]; then
  echo "Fetching docs (this may take a while)..."
  # `uv` should be installed in the image by the user's environment; fall back to python if not
  if command -v uv >/dev/null 2>&1; then
    uv run fetch_docs.py
  else
    python fetch_docs.py
  fi
fi

# Enforce conservative permissions in llm-docs: remove any execute bits and ensure files are 0644
if [ -d "/app/llm-docs" ]; then
  echo "Hardening permissions in /app/llm-docs (removing execute bits)"
  find /app/llm-docs -type f -exec chmod 0644 {} + || true
  find /app/llm-docs -type d -exec chmod 0755 {} + || true
fi

echo "Initializing metadata DB and syncing from filesystem"
python -m mcp_server.db --no-fetch || true

# Start the server
exec uvicorn mcp_server.main:app --host 0.0.0.0 --port 8000
