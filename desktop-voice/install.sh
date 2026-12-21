#!/bin/sh
# No privilege escalation, foreground actions, external session calls or auto-restarts.
set -eu
umask 077
cd "$(dirname "$0")"
root="${GBOARD_VOICE_HOME:-$HOME/.local/share/gboard-local-voice}"
export GBOARD_VOICE_HOME="$root"
if [ "${1:-}" = '--disable' ]; then exec /usr/bin/python3 -B deploy.py --disable; fi
worker/install.sh "$@"
build=$(mktemp -d)
trap 'rm -rf -- "$build"' EXIT
addon/build.sh "$build"
cmake --install "$build" --prefix "$root"
/usr/bin/python3 -B deploy.py
