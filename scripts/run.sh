#!/usr/bin/env bash
# Launch Offline SeisComP from any directory.
set -e
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"

SC_ROOT="${SEISCOMP_ROOT:-$HOME/seiscomp}"
export LD_LIBRARY_PATH="$SC_ROOT/lib:${LD_LIBRARY_PATH:-}"
export PATH="$SC_ROOT/bin:$PATH"
export PYTHONPATH="$SC_ROOT/lib/python:$PROJECT_DIR:${PYTHONPATH:-}"
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-xcb}"

cd "$PROJECT_DIR"
exec python3 main.py "$@"
