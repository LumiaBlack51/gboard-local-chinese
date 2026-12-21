#!/usr/bin/env bash
# Ubuntu: use the matching installed runtime and unpack the dev headers locally.
set -euo pipefail
src="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "${1:?usage: build.sh /path/to/build}"
build="$(cd "$1" && pwd)"
opts=()
if ! compgen -G '/usr/lib/*/cmake/Fcitx5Core/Fcitx5CoreConfig.cmake' >/dev/null && [[ -z "${CMAKE_PREFIX_PATH:-}" ]]; then
    deps="$build/fcitx-dev"
    version="$(dpkg-query -W -f='${Version}' libfcitx5core7)"
    arch="$(dpkg-query -W -f='${Architecture}' libfcitx5core7)"
    root="$deps/$version-$arch"
    if [[ ! -e "$root/.ready" ]]; then
        mkdir -p "$root"
        (
            cd "$root"
            apt-get download "libfcitx5core-dev=$version" "libfcitx5config-dev=$version" "libfcitx5utils-dev=$version"
            for deb in ./*.deb; do dpkg-deb -x "$deb" .; done
            for dir in usr/lib/*/cmake/Fcitx5Core; do
                libdir="${dir%/cmake/Fcitx5Core}"
                for lib in /"$libdir"/libFcitx5{Core,Config,Utils}.so.*; do
                    ln -sfn "$lib" "$libdir/"
                done
            done
            touch .ready
        )
    fi
    opts+=("-DCMAKE_PREFIX_PATH=$root/usr" "-DLOCALVOICE_HEADERS=$root/usr/include/Fcitx5")
fi
cmake -S "$src" -B "$build" -DCMAKE_BUILD_TYPE=Release "${opts[@]}"
cmake --build "$build" --parallel
