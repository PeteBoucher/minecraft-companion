#!/usr/bin/env bash
# Start Steve's brain with the settings from .env.
#   ./start-brain.sh         normal
#   ./start-brain.sh --dev   restart whenever anything in brain/ changes (code, persona, knowledge YAML)
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -f .env ]]; then
  echo "No .env found; copy .env.example to .env first." >&2
  exit 1
fi
set -a
source .env
set +a
if [[ "${1:-}" == "--dev" ]]; then
  exec uv run watchfiles --sigint-timeout 5 'python -m brain.main' brain
fi
exec uv run python -m brain.main
