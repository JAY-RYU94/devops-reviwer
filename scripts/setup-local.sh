#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repository_dir="$(cd "$script_dir/.." && pwd)"
python_command="${PYTHON:-python3}"

cd "$repository_dir"

if ! command -v "$python_command" >/dev/null 2>&1; then
  echo "Python command not found: $python_command" >&2
  exit 1
fi

"$python_command" - <<'PY'
import sys

if sys.version_info < (3, 11):
    raise SystemExit("Python 3.11 or newer is required.")
PY

if [[ ! -d .venv ]]; then
  "$python_command" -m venv .venv
fi

.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -e '.[dev]'

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env from .env.example"
else
  echo "Kept existing .env"
fi

echo
echo "Setup complete."
echo "  make test"
echo "  make local-fixture BASE=HEAD~1"
echo "  make local-review BASE=main"
