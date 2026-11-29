set -e

platform=$1
build="build/$platform"
app="$build/src/Fcitx5.app"

has_dl=0

executables=(
  "$app/Fcitx5"
  "$app/Frameworks/FcitxRuntime.framework/FcitxRuntime"
)

while IFS= read -r keyboard; do
  [[ -n "$keyboard" ]] || continue
  executables+=("$app/PlugIns/$keyboard.appex/$keyboard")
done < "$build/keyboard-extensions.txt"

for appex in "$app/PlugIns"/*.appex; do
  [[ -d "$appex" ]] || continue
  keyboard=${appex##*/}
  if ! grep -Fxq "${keyboard%.appex}" "$build/keyboard-extensions.txt"; then
    printf 'Unexpected keyboard extension: %s\n' "$keyboard" >&2
    exit 1
  fi
done

for executable in "${executables[@]}"; do
  output=$(nm "$executable")
  if echo "$output" | grep dlopen && printf 'in: %s\n' "$executable"; then
    has_dl=1
  fi
done

exit $has_dl
