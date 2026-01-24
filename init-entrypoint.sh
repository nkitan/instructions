#!/bin/sh
set -e

# This entrypoint runs as an unprivileged user (UID 10001).
# It verifies that mounted work directories are writable before proceeding.

echo "Init entrypoint: verifying write access to /work and /work/llm-docs"

# Check /work
if [ ! -w "/work" ]; then
  echo "ERROR: /work is not writable by this container's user.\n       Ensure host mount is writable for UID 10001 or run the container with appropriate --user mapping." >&2
  exit 2
fi

# Check or create llm-docs
if [ -d "/work/llm-docs" ]; then
  if [ ! -w "/work/llm-docs" ]; then
    echo "ERROR: /work/llm-docs exists but is not writable by the container user (UID=$(id -u))." >&2
    echo "       Recommended: chown -R 10001:10001 ./llm-docs on the host or mount the volume with proper permissions." >&2
    exit 2
  fi
else
  # try to create it
  mkdir -p /work/llm-docs
  chmod 0755 /work/llm-docs || true
fi

# All checks passed; run the requested command
exec "$@"
