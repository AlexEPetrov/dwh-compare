#!/usr/bin/env bash
# Run CLI without installing the package (PYTHONPATH=src).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

if [[ ! -x .venv/bin/python ]]; then
  echo "No .venv — run ./setup.sh first" >&2
  exit 1
fi

export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
# Read dotenv as data (not as executable Bash). Explicit environment wins.
if [[ -f "$ROOT/.env" ]]; then
  exec .venv/bin/python -c '
import os
import sys
try:
    from dotenv import load_dotenv
except ImportError:
    sys.exit("Missing python-dotenv — run ./setup.sh again")
load_dotenv(dotenv_path=sys.argv[1], override=False, interpolate=False)
os.execv(sys.executable, [sys.executable, "-m", "dwh_compare", *sys.argv[2:]])
' "$ROOT/.env" "$@"
fi

exec .venv/bin/python -m dwh_compare "$@"

