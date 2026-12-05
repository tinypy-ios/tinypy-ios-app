English
|
[中文](README.zh-CN.md)

# TinyPY for iPhone

TinyPY is a standalone Simplified Chinese Pinyin keyboard. It brings TinyPY’s English glosses and candidate deletion and recovery to iPhone.

**Install (beta):** Install Apple’s TestFlight from the App Store, then open the [TinyPY public test link](https://testflight.apple.com/join/Js2aVv2V) on the iPhone and tap Accept, then Install. No device registration or Developer Mode is needed. Add **TinyPY 拼音** in Settings → General → Keyboard → Keyboards. Full Access lets the keyboard share its dictionary, deletion records, and settings with the app; typing works without it.

This beta, 2.1.4 (3401), has only been run on iOS 27 simulators; nobody has used it on a real iPhone yet. **关于 TinyPY** shows commit `23a38ac` (`563353f` is the previous build, 3006).

- Changed since build 3006: when the candidate list has changed under the menu, a confirmed deletion is applied to the candidate by its text, or the keyboard says 「没删掉，请再长按一次」 (45 of 45 recorded taps on 删除 deleted the word; the fallback path has not fired in a test, and the keyboard cannot always tell that a deletion did nothing, so look at the strip and long-press again if the word is still there); every read of the host's text field is guarded, which removes one cause of the crash at appearance (no keyboard crash report in 20 test jobs); a whole `user_english_gloss.tsv` from the Windows or Android version can be imported, and a personal gloss can be tied to a reading; the candidate strip shows whole candidates only; the Full Access check uses a one-time challenge, so a field that happens to hold the old fixed phrase gets no reply.
- Still open: a crash inside the system's own code as the keyboard appears cannot be caught (seen once in about 390 recorded keyboard appearances of this build on the simulator; it is triggered by our own read of the text field in viewWillAppear, which a later build will move; hide the keyboard and tap the field again, or hold the globe key and pick TinyPY); after the keyboard process is killed the system keyboard comes up, and on the simulator TinyPY did not return by itself within 60 s, but hiding the keyboard and tapping the field again brought it back in 2 s (one measurement); a 20,000-line gloss table imports correctly; in one keyboard process, going from a 3,000-line to a 20,000-line table added 5.4 MiB (41.7 to 47.1 MiB, one measurement; own budget 60), so start with 5,000 entries or fewer; a number or URL field may show letters for a moment; VoiceOver, iPad, a gloss table on a real phone, and updating from an older build are untried.

For iOS issues, tell the person who sent the link what happened and include the device, the iOS version, and the version and commit shown in **关于 TinyPY**. The full notes are in [中文](README.zh-CN.md).

## Build for simulator
This project is NOT managed by Xcode, but Xcode 27.1 is needed for iOS SDK.

Below assumes Apple Silicon.
For Intel, replace all `SIMULATORARM64` with `SIMULATOR64`.

### Install dependencies
```sh
brew install cmake ninja gettext pkg-config
./scripts/install-deps.sh SIMULATORARM64
```

### Apply patches
```sh
./scripts/patch.sh
```

### Build with CMake
```sh
cmake -B build/SIMULATORARM64 -G Ninja -DCMAKE_BUILD_TYPE=Debug -DPLATFORM=SIMULATORARM64
cmake --build build/SIMULATORARM64 && ./scripts/code-sign.sh SIMULATORARM64
```

You can also use `Cmd+Shift+B` in VSCode to execute a task.

### Play with simulator
```sh
xcrun simctl list devices
xcrun simctl boot UUID
open /Applications/Xcode.app/Contents/Applications/DeviceHub.app
xcrun simctl install booted build/SIMULATORARM64/src/Fcitx5.app
```
After the first time you execute `xcrun simctl install`,
add **TinyPY 拼音** in Settings → General → Keyboard → Keyboards → Add New Keyboard.

* Simulator is not emulator (virtual machine). Simulator file system is mapped from host filesystem. A process in simulator is a process in macOS.
* App and input method (custom keyboard extension) are different programs. They share a directory (via App Group) in ~/Library/Developer/CoreSimulator/Devices/UUID/data/Containers/Shared/AppGroup.

## Test
### E2E test
```sh
npm i -g appium
appium driver install xcuitest
pip install -r appium/requirements.txt
pytest appium
```
Use `/Applications/Xcode.app/Contents/Applications/Accessibility Inspector.app` to check identifier of UI elements.

## Build for iOS device
These contributor commands generate the **unsigned** `Fcitx5.ipa`; `Fcitx5.app` is the internal bundle name. The beta is distributed through TestFlight: the `TinyPY Ad Hoc` workflow (`operation=testflight`, then `testflight-public`) signs and uploads the verified OS64 artifact. Its Ad Hoc operations, which serve a signed `TinyPY.ipa` from a private Safari installation page to registered devices, are an alternate route that is not in use.

Below assumes you've already done with simulator.

```sh
./scripts/install-deps.sh OS64
cmake -B build/OS64 -G Ninja -DCMAKE_BUILD_TYPE=Release -DPLATFORM=OS64
cmake --build build/OS64
cd build/OS64/src && rm -rf Payload Fcitx5.ipa && mkdir Payload
cp -r Fcitx5.app Payload && zip -r Fcitx5.ipa Payload
```

## Real device debug

### OOM
There is a 77 MB memory limit for keyboard extension.
When memory approaches the limit, you will see in Console.app like `Received memory warning.` for the process.
Later if memory exceeds the limit, you will see
```
memorystatus: keyboard [14871] exceeded mem limit: ActiveHard 77 MB (fatal)
memorystatus: killing process 14871 [keyboard] in high band FOREGROUND (100) - memorystatus_available_pages: 121469
keyboard[14871] Corpse allowed 1 of 5
1817600.392 memorystatus: killing_specific_process pid 14871 [keyboard] (per-process-limit 100 16s rf:-) 78848KB - memorystatus_available_pages: 121472
```

See [Keyboard extension memory profiling](docs/memory.md) for a repeatable investigation procedure and [the September 2026 Chinese keyboard investigation](docs/memory-investigations/chinese-2026-09.md) for a worked example.

### Memory monitor
Use `/Applications/Xcode.app/Contents/Applications/Instruments.app`'s `Activity Monitor`. If Instruments cannot see a connected phone, follow the [real-device Instruments setup and DDI troubleshooting procedure](docs/memory.md#real-device-instruments-setup).

### Crash
Crash reports are available in `Settings` -> `Privacy & Security` -> `Analytics & Improvements` -> `Analytics Data`.
Send them to mac and open with Console.app.

## Credits
The TinyPY author created the input scheme, English glosses, and deletion and recovery rules. The iOS port builds on Qijia Liu’s [fcitx5-ios](https://github.com/fcitx-contrib/fcitx5-ios) (GPL-3.0), the [RIME engine](https://github.com/rime/librime), and [rime-ice](https://github.com/iDvel/rime-ice). See [third-party credits](./CREDITS.md).
