set -e

platform=$1
app="build/$platform/src/Fcitx5.app"
entitlements="build/$platform/assets"

for appex in "$app/PlugIns"/*.appex; do
  [ -d "$appex" ] || continue
  /usr/bin/codesign --force --sign - --entitlements "$entitlements/keyboard.entitlements" --deep "$appex"
done

/usr/bin/codesign --force --sign - --entitlements "$entitlements/app.entitlements" --deep "$app"
