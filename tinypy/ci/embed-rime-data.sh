#!/usr/bin/env bash
set -euo pipefail

rime_data="$1/PlugIns/Rime.appex/share/rime-data"
test -d "$rime_data/opencc"
test -f "$2"
for entry in "$rime_data"/*; do
  if [[ ${entry##*/} != opencc ]]; then
    rm -rf -- "$entry"
  fi
done
rm -f -- "$rime_data/.tinypy-data-version"
tar xf "$2" -C "$rime_data"
