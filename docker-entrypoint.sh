#!/bin/sh
# Container entrypoint: make the single writable directory usable, then run as
# the unprivileged "app" user. There are no log or debug directories.
set -eu

state_dir="${SAMAD_STATE_DIR:-/data}"

prepare_dir() {
    dir="$1"
    mkdir -p "$dir"
    case "$dir" in
        /|.|"") ;;  # never recursively chown the image root or /app
        *) chown -R app:app "$dir" 2>/dev/null || true ;;
    esac
}

prepare_dir "$state_dir"

export HOME=/home/app
export TZ="${TZ:-Asia/Tehran}"
export SAMAD_STATE_DIR="$state_dir"
export SAMAD_STATE_FILE="${SAMAD_STATE_FILE:-$state_dir/state.json}"
export SAMAD_LOCK_FILE="${SAMAD_LOCK_FILE:-$state_dir/run.lock}"

exec gosu app "$@"
