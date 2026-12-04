#!/usr/bin/env bash
# Start Steve's body (the mineflayer bot) with the settings from .env.
#   ./start-body.sh         normal
#   ./start-body.sh --dev   restart whenever body/*.js changes (Steve rejoins the server)
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -f .env ]]; then
  echo "No .env found; copy .env.example to .env first." >&2
  exit 1
fi
set -a
source .env
set +a
cd body
if [[ "${1:-}" == "--dev" ]]; then
  exec npm run dev
fi
exec npm start
