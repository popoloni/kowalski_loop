#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
PYTHON="${KOWALSKI_BOOTSTRAP_PYTHON:-/opt/homebrew/bin/python3.11}"
if [ ! -x "$PYTHON" ]; then
  printf '%s\n' 'Install native Python 3.11 first (brew install python@3.11), or set KOWALSKI_BOOTSTRAP_PYTHON.' >&2
  exit 2
fi
if [ ! -x env/bin/python ]; then
  "$PYTHON" -m venv env
fi
env/bin/python -m pip install -e '.[test]'
env/bin/python -m pip check
printf '%s\n' 'Installed only the Kowalski controller. Model weights and existing MLX environments were not modified.'
