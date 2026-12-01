#!/usr/bin/env bash
# Usage: record-sdk-version.sh <path to Fcitx5.app> <OS64 | SIMULATOR64 | SIMULATORARM64>
#
# The swiftc link step writes the deployment target into LC_BUILD_VERSION's sdk field (sdk 16.3) even
# though it links with -sdk .../iPhoneOS27.1.sdk (ci 46749067997 printed the link line). App Store
# Connect refuses such binaries (ITMS-90725, TestFlight run 46746039156), and iOS would treat the app as
# built with the 16.3 SDK. The code was compiled and linked against the SDK Xcode reports, so record that
# SDK, keep the deployment target and the linker's tool entries, and restore the ad hoc signature the
# linker had made. ci.yml checks the result in the next step.
set -euo pipefail
app="$1"
if [[ "$2" == OS64 ]]; then sdk_name=iphoneos platform=ios; else sdk_name=iphonesimulator platform=iossim; fi
sdk=$(xcrun --sdk "$sdk_name" --show-sdk-version)

for binary in Fcitx5 PlugIns/Rime.appex/Rime Frameworks/FcitxRuntime.framework/FcitxRuntime; do
  path="$app/$binary"
  build=$(xcrun vtool -show-build "$path")
  minos=$(awk '$1 == "minos" { print $2; exit }' <<< "$build")
  [[ -n "$minos" ]] || { echo "::error::$binary has no LC_BUILD_VERSION"; exit 1; }
  tools=()
  while read -r tool version; do
    tools+=(-tool "$(tr '[:upper:]' '[:lower:]' <<< "$tool")" "$version")
  done < <(awk '$1 == "tool" { tool = $2 } $1 == "version" && tool { print tool, $2; tool = "" }' <<< "$build")
  codesign --remove-signature "$path" 2> /dev/null || true
  xcrun vtool -set-build-version "$platform" "$minos" "$sdk" ${tools[@]+"${tools[@]}"} -replace -output "$path.sdk" "$path"
  mv "$path.sdk" "$path"
  codesign --force --sign - "$path"
  echo "$binary: minos $minos, sdk $sdk, tools ${tools[*]+${tools[*]}}"
done
