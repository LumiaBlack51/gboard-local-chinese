#!/usr/bin/env bash
set -euo pipefail
: "${SERIAL:?Set SERIAL to the test device serial}"
for mode in short endpoint long silent cancel short; do
  echo "--- $mode"
  result=$(adb -s "$SERIAL" shell am instrument -w -e mode "$mode" local.gboard.qwencheck/.PipeCheck)
  printf '%s\n' "$result"
  grep -q '^INSTRUMENTATION_CODE: -1' <<< "$result"
done
