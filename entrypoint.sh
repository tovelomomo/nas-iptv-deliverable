#!/bin/sh
set -eu
python3 tools/seed_data.py
if [ "${IPTV_ROLE:-admin}" = "admin" ] && [ -z "${PUBLIC_BASE_URL:-}" ]; then
  python3 tools/export_local.py || true
fi
exec "$@"
