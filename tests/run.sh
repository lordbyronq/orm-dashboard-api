#!/usr/bin/env bash
# Run backend tests against the fast venv at /Users/byronquine/.local/share/iorm-api-venv.
#
# Why this script exists: the repo's bundled .venv lives inside iCloud-synced
# Documents, which makes every Python import 10-50x slower than normal. The
# fast venv was created outside iCloud (~/.local/share/iorm-api-venv) and
# mirrors requirements.txt. Use this wrapper for any pytest invocation during
# development; production deploys (Railway) build their own venv inside Docker
# so they are unaffected.
#
# Usage:
#   ./tests/run.sh                          # run full suite
#   ./tests/run.sh tests/test_foo.py        # one file
#   ./tests/run.sh tests/test_foo.py::bar   # one test
#   ./tests/run.sh -k "submit and 401"      # by keyword
#
# Any extra args are forwarded to pytest.

set -euo pipefail

FAST_VENV="${IORM_API_VENV:-/Users/byronquine/.local/share/iorm-api-venv}"

if [[ ! -x "$FAST_VENV/bin/pytest" ]]; then
    echo "Fast venv not found at $FAST_VENV." >&2
    echo "Recreate it with:" >&2
    echo "  python3.11 -m venv $FAST_VENV" >&2
    echo "  $FAST_VENV/bin/pip install -r requirements.txt" >&2
    exit 1
fi

cd "$(dirname "$0")/.."

export DATABASE_URL="${DATABASE_URL:-sqlite:///:memory:}"
export AUTH_ENABLED="${AUTH_ENABLED:-false}"
export ENVIRONMENT="${ENVIRONMENT:-test}"

exec "$FAST_VENV/bin/pytest" "$@"
