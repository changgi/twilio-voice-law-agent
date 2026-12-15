#!/usr/bin/env bash
# Local demo: server + optional tunnel instructions.
set -euo pipefail
PORT="${PORT:-8000}"
export PUBLIC_BASE_URL="${PUBLIC_BASE_URL:-http://localhost:${PORT}}"
echo "start http://localhost:${PORT}/simulator"
exec uvicorn app.main:app --reload --port "${PORT}"
