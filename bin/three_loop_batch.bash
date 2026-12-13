#!/usr/bin/env bash
# Generic three-loop batch tool: init / start / resume / status / doctor / discover / docker. See LOCAL-THREE-LOOP_README.md.
set -euo pipefail
export THREE_LOOP_CALLER_DIR="$PWD"
source "$(dirname "${BASH_SOURCE[0]}")/_python.bash"
exec "$KOWALSKI_PYTHON" -m llmstack.tools.three_loop_batch "$@"
