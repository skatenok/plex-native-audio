#!/bin/sh
set -eu

# The container starts as root only to fix ownership of the config volume,
# then immediately drops to PUID:PGID. Media is intentionally not chowned:
# libraries can be huge, and read-only media is enough for hashing (sidecar
# writes fall back to a Plex upload).
if [ "$(id -u)" = "0" ]; then
    PUID="${PUID:-1000}"
    PGID="${PGID:-1000}"

    mkdir -p /config
    chown -R "$PUID:$PGID" /config 2>/dev/null || true

    exec su-exec "$PUID:$PGID" python -m app "$@"
fi

exec python -m app "$@"
