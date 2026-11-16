#!/bin/bash
# Start Local Portrait Studio (works offline).
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python ]]; then
  echo "First run ./setup_mac.sh (one time, needs the internet)."
  exit 1
fi
exec .venv/bin/python -m portrait_studio "$@"
