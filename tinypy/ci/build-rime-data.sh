#!/usr/bin/env bash
set -euo pipefail

rime_ice=$1
output=$(mkdir -p "$2" && cd "$2" && pwd)
deployer="$output/rime_deployer"
curl -fsSL https://github.com/rimeinn/deploy-schema/releases/download/latest/rime_deployer -o "$deployer"
(cd "$output" && printf '%s\n' 'fb746bf6e874959115ac0e7b10af07bd55fc86697d9263e0c2712f67c1d7604f  rime_deployer' | sha256sum -c -)
chmod +x "$deployer"

python3 -B tinypy/tools/build_pack.py --rime-ice "$rime_ice" --src tinypy/rime-config --out "$output"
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
  en_dicts/cn_en.txt data/english_gloss.bkt .tinypy-data-version
