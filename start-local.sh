#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")"
export ARENA_HOST=127.0.0.1
export ARENA_AUDIT_DIR="${ARENA_AUDIT_DIR:-$PWD/audit}"
export ARENA_DB="${ARENA_DB:-$PWD/data/arena.db}"
exec python3 -m arena.server
