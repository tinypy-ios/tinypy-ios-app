English
|
[中文](README.zh-CN.md)

# TinyPY for iPhone

TinyPY is a standalone Simplified Chinese Pinyin keyboard. It brings TinyPY’s English glosses and candidate deletion and recovery to iPhone, plus a hold-to-talk voice key.

**Install (beta):** Install Apple’s TestFlight from the App Store, then open the [TinyPY public test link](https://testflight.apple.com/join/Js2aVv2V) on the iPhone and tap Accept, then Install. No device registration or Developer Mode is needed. Add **TinyPY 拼音** in Settings → General → Keyboard → Keyboards. Full Access lets the keyboard share its dictionary, deletion records, and settings with the app, and the voice key needs it; typing works without it.

This beta is 2.1.4 (4301). **关于 TinyPY** shows commit `8f76dfa`. The simulator results below are from this build on iOS 27 simulators. Updating from build 3401 or 3801 has yet to be tested on an iPhone, so whether settings, deletion records, and personal glosses carry over is still open. The download is about 384 MB, the same as 3801 (3401 was about 44 MB) (our own CI-built package; TestFlight may show a slightly different figure) because of the grammar model, so use Wi-Fi.

- Changed since build 3801:
  - The grammar model's settings are tuned. On 520 everyday sentences, first-candidate hits went from 410 (3801) to 425 (370 without the model). 我想去买东西 and 不好意思我迟到了 are right again; 26 sentences are still worse than without the model, for example 我今天在家待着 comes out as 带着.
  - After a long-press delete the candidate strip shows 已删除「…」 for a little over a second; when nothing was deleted it asks for another long-press.
  - Keys pressed while the keyboard is still appearing are queued and replayed once it is ready, unless you moved to another field or switched between letters, numbers or symbols in between; then they are dropped rather than typed into the wrong place. Hiding the keyboard no longer reads the text field.
  - The last row of glosses in the expanded candidates no longer touches the edge.
  - Personal gloss tables are limited to 5,000 entries. With 5,000 imported, the keyboard peaked at 46 MiB in the simulator. **If your table is larger, stay on 3801 for now:** 3801 used tables up to 20,000 entries and 1 MiB, while this build ignores a table over either limit entirely. TestFlight keeps 3801 under Previous Builds.
- Changed since build 3401 (already in 3801):
  - The space bar reads **TinyPY 拼音** or **TinyPY English**, so you can tell which keyboard is on; the label dims after about 2.5 s and hides while you compose.
  - Long-press the 中/英 key for a menu item that turns the English gloss line off or on, without Full Access.
  - A grammar model (wanxiang LTS, pinned to the 2026-12-06 copy) ranks multi-word phrases and sentences better. See "Changed since build 3801" for the ranking numbers. Single words keep the same first page; the first page holds at most one emoji, never in places 1 or 2.
  - Hold the TinyPY mic left of the space bar and speak when you see 「正在听」. Release to insert the text. The mic at the bottom right is Apple dictation. To use TinyPY voice, enable Full Access and allow microphone access in the app. You can hide the TinyPY mic under 语音输入 in the app. If the keyboard cannot record, TinyPY opens the app to record and you return with the link at the top left. Only the switch and the hold-to-talk status were tested, on simulators.
  - Audio is held briefly in memory. When the app records, it also writes a temporary audio file and deletes it after recognition or cancellation. Audio goes through a relay to a Google model for transcription. The relay access key is built into the app, so the daily allowance is the relay's only protection against abuse. The server side was outside this app review. When the allowance runs out, the keyboard shows 「每日语音额度已用完」.
  - Personal gloss tables are limited to 5,000 entries and 256 KiB. If an import would put the saved table over either limit, TinyPY keeps the existing table. If an older table already exceeds either limit, the keyboard uses built-in glosses until you trim it.
  - New icon (a cobalt 拼 seal) and a polished app and keyboard: one status row, 开/关 beside switches, whole-cell candidates, a 3-column expanded grid, a split 中/英 label.
  - The remaining crash at keyboard appearance (a read of the text field just before the keyboard appears, crashing inside the system's own code; once in about 390 recorded appearances of 3401 on the simulator) is avoided by reading the text field only after the keyboard has appeared. No keyboard crash in the three simulator test runs since; at the old rate that does not prove it is gone.
  - iPhone Duo (the foldable): the keyboard now sizes itself by the screen it is shown on. On the inner screen it could be measured against the cover screen and taken for a phone on its side, which gave a short candidate strip, small text and keys over the strip. When iOS shows no globe key, the keyboard draws its own. Tested only on the simulator's cover screen (the simulator cannot unfold), so the inner screen still needs a real phone.
  - Memory in simulator typing tests (no gloss table imported): about 35 MiB at start, about 52 MiB after 150 sentences, and at most 56.8 MiB after typing on in Messages, against our own budget of 60 MiB.
- Still open: in a number or URL field the letters layout can show for a moment, with a blank return key until the field is read; after the keyboard process is killed the system keyboard comes up, and on the simulator TinyPY did not return by itself within 60 s, but hiding the keyboard and tapping the field again brought it back in 2 s (one measurement); VoiceOver, iPad, and personal gloss tables still need testing on physical devices.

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
