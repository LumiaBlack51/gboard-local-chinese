#!/bin/sh
# Run from the source checkout. Installs only this user's runtime and models.
set -eu
umask 077
here=$(CDPATH= cd "$(dirname "$0")" && pwd)
root=${GBOARD_VOICE_HOME:-"$HOME/.local/share/gboard-local-voice"}
mkdir -p "$root"
if [ ! -x "$root/venv/bin/python" ]; then
    python3 -m venv "$root/venv"
fi
"$root/venv/bin/python" -m pip install --disable-pip-version-check \
    --require-hashes --only-binary=:all: -r "$here/requirements.txt"
exec "$root/venv/bin/python" "$here/install_models.py" "$@"
