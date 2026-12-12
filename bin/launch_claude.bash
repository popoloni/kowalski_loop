#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_python.bash"
exec "$KOWALSKI_PYTHON" -m llmstack.cli interactive "$@"
