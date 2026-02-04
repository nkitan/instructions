#!/bin/sh
set -e

# This entrypoint runs as an unprivileged user (UID 10001).
# It verifies that mounted work directories are writable before proceeding.

echo "Init entrypoint: verifying write access to /work/llm-docs and /work/libraries.json"

# Verify llm-docs is writable (init writes files there)
if [ -d "/work/llm-docs" ]; then
  if [ ! -w "/work/llm-docs" ]; then
    echo "WARNING: /work/llm-docs exists but appears not writable by UID=$(id -u). Proceeding anyway..." >&2
  fi
else
  # try to create it
  mkdir -p /work/llm-docs
  chmod 0755 /work/llm-docs || true
fi

# Ensure libraries.json exists and is writable/creatable
if [ -e "/work/libraries.json" ]; then
  if [ ! -w "/work/libraries.json" ]; then
    echo "WARNING: /work/libraries.json exists but appears not writable by UID=$(id -u). Proceeding anyway..." >&2
  fi
else
  # try to create it
  touch /work/libraries.json || (echo "ERROR: cannot create /work/libraries.json" >&2; exit 2)
  chmod 0644 /work/libraries.json || true
fi

# All checks passed; run the requested command
exec "$@"
