#!/bin/bash
# Double-click in Finder to start Local Portrait Studio.
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python ]]; then
  echo "First run ./setup_mac.sh in Terminal (one time, needs the internet)."
  read -r -p "Press Return to close."
  exit 1
fi
exec .venv/bin/python -m portrait_studio "$@"
