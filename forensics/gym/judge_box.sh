#!/usr/bin/env bash
# Launch the serial Gym judge using this checkout's Python environment.
set -euo pipefail
app="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$app"
exec "$app/.venv/bin/python" -m forensics.gym.judge_box "$@"
