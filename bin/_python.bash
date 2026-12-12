#!/usr/bin/env bash
# Sourced by all normal launchers: never inherit an arbitrary Conda interpreter.
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
if [ -x "$ROOT_DIR/env/bin/python" ]; then
  KOWALSKI_PYTHON="$ROOT_DIR/env/bin/python"
elif [ -x "$ROOT_DIR/.venv-m4/bin/python" ]; then
  KOWALSKI_PYTHON="$ROOT_DIR/.venv-m4/bin/python"
else
  printf '%s\n' 'Missing orchestration environment. Run bin/install_kowalski.bash. Existing model environments will not be changed.' >&2
  return 2
fi
export PYTHONUNBUFFERED=1
