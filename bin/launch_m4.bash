#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_python.bash"
printf '%s\n' 'Deprecated alias: all commands use llmstack_config.json. Prefer bin/kowalski.bash.' >&2
exec "$KOWALSKI_PYTHON" -m llmstack.cli m4 "$@"
