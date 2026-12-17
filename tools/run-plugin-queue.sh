#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export PATH=/usr/bin:/bin
export PYTHONDONTWRITEBYTECODE=1
exec python3 tools/plugin_pool.py --pending
