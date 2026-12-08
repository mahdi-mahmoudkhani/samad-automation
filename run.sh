#!/usr/bin/env bash
# Local runner for the browser or API version.
#
#   ./run.sh              # browser version, one run
#   ./run.sh api          # API version, one run
#   ./run.sh scheduler    # long-running Tuesday/Wednesday scheduler (API)
#   ./run.sh scheduler-browser
#
# Docker is the recommended deployment. This script only creates a virtual
# environment, installs dependencies, loads .env, and starts the selected entry
# point. The application itself writes no logs and no console output.
set -euo pipefail

cd "$(dirname "$0")"

MODE="${1:-browser}"
PYTHON="${PYTHON:-python3}"

if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
    echo "ERROR: Python 3.10 or newer is required." >&2
    exit 1
fi

if [ ! -d ".venv" ]; then
    echo "Creating virtual environment (.venv)..."
    "$PYTHON" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --quiet --upgrade pip || true

case "$MODE" in
    api|scheduler)
        REQ_FILE="requirements-api.txt"
        ;;
    *)
        REQ_FILE="requirements.txt"
        ;;
esac

installed=0
for attempt in 1 2 3 4; do
    if python -m pip install --quiet -r "$REQ_FILE"; then
        installed=1
        break
    fi
    delay=$((attempt * 3))
    echo "Dependency install failed (attempt ${attempt}/4); retrying in ${delay}s..." >&2
    sleep "$delay"
done
if [ "$installed" -ne 1 ]; then
    echo "ERROR: could not install Python dependencies. Check your internet/VPN." >&2
    exit 1
fi

if [ -f ".env" ]; then
    set -a
    # shellcheck disable=SC1091
    . ./.env
    set +a
fi

case "$MODE" in
    browser|selenium)
        exec python main.py
        ;;
    api)
        exec python api_main.py
        ;;
    scheduler)
        exec python scheduler_main.py --implementation api
        ;;
    scheduler-browser)
        exec python scheduler_main.py --implementation browser
        ;;
    *)
        echo "Usage: $0 [browser|api|scheduler|scheduler-browser]" >&2
        exit 2
        ;;
esac
