#!/bin/sh
set -eu
if [ -z "${REDIS_URL:-}" ]; then
    # Isolate the ephemeral broker inside this container. Listen on loopback only.
    socket_dir=$(mktemp -d)
    redis-server --bind 127.0.0.1 --port 6395 --protected-mode yes \
      --dir "$socket_dir" --save '' --appendonly no --maxmemory 16mb --maxmemory-policy noeviction --daemonize yes
    export REDIS_URL="redis://127.0.0.1:6395/0"
    export EMBED_WORKER=1
fi
exec gunicorn --bind "0.0.0.0:${PORT:-8000}" --workers 1 --threads 3 --timeout 180 app:app
