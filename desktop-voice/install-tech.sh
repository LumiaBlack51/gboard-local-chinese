#!/bin/sh
# Optional extension. The desktop add-on must already be installed.
set -eu
umask 077
base="${GBOARD_VOICE_HOME:-$HOME/.local/share/gboard-local-voice}"
python="$base/venv/bin/python"
here=$(CDPATH= cd "$(dirname "$0")" && pwd)
export GBOARD_VOICE_HOME="$base"
test -x "$python" && test -e "$base/worker/technical.py" || {
    echo '请先安装当前版本的桌面语音插件。' >&2
    exit 1
}
cache="${VOICE_GLOSSARY_CACHE:-$base/cache/terminology-sources}"
case " $* " in
    *' --offline '*) "$python" -B -s -c 'from rapidfuzz import fuzz' ;;
    *) "$python" -B -s -m pip install --disable-pip-version-check --only-binary=:all: \
           --require-hashes -r "$here/worker/requirements-tech.txt" ;;
esac
cd "$here"
/usr/bin/python3 -B glossary/build.py --cache "$cache" --output "$base/technical/terms.tsv" "$@"
"$python" -B -s -m worker.technical "$base/technical/terms.tsv" --output "$base/technical/index.json"
