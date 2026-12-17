#!/usr/bin/env bash
set -euo pipefail
trap 'echo "build-rime-data.sh: line $LINENO failed: $BASH_COMMAND" >&2' ERR

rime_ice=$1
output=$(mkdir -p "$2" && cd "$2" && pwd)
deployer="$output/rime_deployer"
grammar_choice="${TINYPY_GRAMMAR:-wanxiang-lts}"
grammar_cache="${TINYPY_GRAMMAR_CACHE:-${RUNNER_TEMP:-${TMPDIR:-/tmp}}/tinypy-grammar-cache}"
grammar_url=""
grammar_name=""
grammar_language=""
grammar_size=""
grammar_sha256=""

case "$grammar_choice" in
  wanxiang-lts)
    grammar_url="https://github.com/tinypy-ios/tinypy-ios-app/releases/download/grammar-wanxiang-lts-20261206/wanxiang-lts-zh-hans.gram"
    grammar_name="wanxiang-lts-zh-hans.gram"
    grammar_language="wanxiang-lts-zh-hans"
    grammar_size=382124076
    grammar_sha256=9f521bdb673cd6b75d48c720955b4fdccc0dcdf746bde605b810026e54448a2f
    ;;
  bgw-compact)
    grammar_url="https://github.com/lotem/rime-octagram-data/releases/download/20260712/zh-hans-t-essay-bgw-compact.gram"
    grammar_name="zh-hans-t-essay-bgw-compact.gram"
    grammar_language="zh-hans-t-essay-bgw-compact"
    grammar_size=40925228
    grammar_sha256=d3cb2438c1fdcd6a855dd6ca8f5c1060a29273c6b64c2c2c69af67cd71b6aa7e
    ;;
  none)
    ;;
  *)
    echo "Unsupported TINYPY_GRAMMAR=$grammar_choice (expected wanxiang-lts, bgw-compact, or none)" >&2
    exit 2
    ;;
esac
curl -fsSL https://github.com/rimeinn/deploy-schema/releases/download/latest/rime_deployer -o "$deployer"
(cd "$output" && printf '%s\n' 'fb746bf6e874959115ac0e7b10af07bd55fc86697d9263e0c2712f67c1d7604f  rime_deployer' | sha256sum -c -)
chmod +x "$deployer"

grammar_args=(--grammar-model none)
if [[ -n "$grammar_name" ]]; then
  mkdir -p "$grammar_cache"
  grammar_file="$grammar_cache/$grammar_sha256-$grammar_name"
  if [[ ! -f "$grammar_file" || "$(stat -c '%s' "$grammar_file")" != "$grammar_size" || "$(sha256sum "$grammar_file" | awk '{print $1}')" != "$grammar_sha256" ]]; then
    rm -f -- "$grammar_file" "$grammar_file.part"
    echo "Downloading required TinyPY grammar model $grammar_name ($grammar_size bytes)"
    curl -fL --retry 3 --retry-all-errors --output "$grammar_file.part" "$grammar_url"
    test "$(stat -c '%s' "$grammar_file.part")" = "$grammar_size"
    printf '%s  %s\n' "$grammar_sha256" "$grammar_file.part" | sha256sum -c -
    mv -- "$grammar_file.part" "$grammar_file"
  fi
  test "$(stat -c '%s' "$grammar_file")" = "$grammar_size"
  printf '%s  %s\n' "$grammar_sha256" "$grammar_file" | sha256sum -c -
  grammar_args=(--grammar-model "$grammar_file" --grammar-language "$grammar_language")
fi

python3 -B tinypy/tools/build_pack.py --rime-ice "$rime_ice" --src tinypy/rime-config --out "$output" "${grammar_args[@]}"
cd "$output/TinyPY-iOS-2.1.4"
"$deployer" --build . . build

test -s build/default.yaml
for schema in rime_ice melt_eng radical_pinyin; do
  for suffix in schema.yaml table.bin prism.bin reverse.bin; do
    test -s "build/$schema.$suffix"
  done
done
test "$(find build -maxdepth 1 -name '*.schema.yaml' | wc -l)" -eq 3

zip -q -r "$output/artifact.zip" build lua opencc custom_phrase.txt personal_symbols.txt \
  en_dicts/cn_en.txt data/english_gloss.bkt data/first_row.bkt data/next_word.bkt \
  .tinypy-data-version
if [[ -n "$grammar_name" ]]; then
  test -s "$grammar_name"
  zip -q "$output/artifact.zip" "$grammar_name"
fi
