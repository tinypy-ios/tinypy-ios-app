English
|
[中文](README.zh-CN.md)

# TinyPY for iPhone

TinyPY is a standalone Simplified Chinese Pinyin keyboard. It brings TinyPY’s English glosses and candidate deletion and recovery to iPhone, plus a hold-to-talk voice key.

**Install (beta):** Install Apple’s TestFlight from the App Store, then open the [TinyPY public test link](https://testflight.apple.com/join/Js2aVv2V) on the iPhone and tap Accept, then Install. No device registration or Developer Mode is needed. Add **TinyPY 拼音** in Settings → General → Keyboard → Keyboards. Full Access lets the keyboard share its dictionary, deletion records, and settings with the app, and the voice key needs it; typing works without it.

This beta, 2.1.4 (3801), has only been run on iOS 27 simulators; it has not been installed on a real iPhone yet. **关于 TinyPY** shows commit `691ae63` (`23a38ac` is the previous build, 3401). The download grows from about 44 MB to about 384 MB (our own CI-built package; TestFlight may show a slightly different figure) because of the grammar model, so use Wi-Fi.

- Changed since build 3401:
  - The space bar reads **TinyPY 拼音** or **TinyPY English**, so you can tell which keyboard is on; the label dims after about 2.5 s and hides while you compose.
  - Long-press the 中/英 key for a menu item that turns the English gloss line off or on, without Full Access.
  - A grammar model (wanxiang LTS, pinned to the 2026-12-06 copy) ranks multi-word phrases and sentences better. On a desktop run with the same dictionary, first-candidate hits on 80 sentences went from 73 to 76: 6 fixed, 3 broken (for example 买 became 卖, 迟到 became 吃到). Single words keep the same first page; the first page holds at most one emoji, never in places 1 or 2.
  - Voice key: hold the mic key left of the space bar to talk, release to insert the text; switch it off with 显示语音键 under 语音输入 in the app. It needs Full Access and microphone permission granted in the app (a keyboard cannot show the permission prompt). The first hold after the keyboard opens shows 「正在准备…」; wait for 「正在听」 before speaking. If the keyboard cannot record, it opens the app to record, and you return with the back link at the top left. Audio goes to a relay server run by the person who sent the link and is transcribed by a Google model; the phone keeps no recording (in-keyboard audio stays in memory, the app's temporary file is deleted after recognition), and the server code is not in this repository. There is a daily allowance; when it is used up the keyboard says 「每日语音额度已用完」. Only the switch and the hold-to-talk status were tested, on simulators; it has never been used on a real iPhone. The microphone at the bottom right under the keyboard is Apple's own dictation; a third-party keyboard cannot remove it, and it has nothing to do with TinyPY's voice key.
  - New icon (a cobalt 拼 seal) and a polished app and keyboard: one status row, 开/关 beside switches, whole-cell candidates, a 3-column expanded grid, a split 中/英 label.
  - The remaining crash at keyboard appearance (a read of the text field just before the keyboard appears, crashing inside the system's own code; once in about 390 recorded appearances of 3401 on the simulator) is avoided by reading the text field only after the keyboard has appeared. No keyboard crash in the three simulator test runs since; at the old rate that does not prove it is gone.
  - iPhone Duo (the foldable): the keyboard now sizes itself by the screen it is shown on. On the inner screen it could be measured against the cover screen and taken for a phone on its side, which gave a short candidate strip, small text and keys over the strip. When iOS shows no globe key, the keyboard draws its own. Tested only on the simulator's cover screen (the simulator cannot unfold), so the inner screen still needs a real phone.
  - Memory in simulator typing tests (no gloss table imported): 33–35 MiB at start, 52.6 MiB peak, against our own budget of 60 MiB.
- Still open: in a number or URL field the letters layout and the previous return-key label can show for a moment (the crash fix makes this more likely); after the keyboard process is killed the system keyboard comes up, and on the simulator TinyPY did not return by itself within 60 s, but hiding the keyboard and tapping the field again brought it back in 2 s (one measurement); a larger gloss table costs memory (on 3401, going from a 3,000-line to a 20,000-line table in one keyboard process added 5.4 MiB, 41.7 to 47.1 MiB, one measurement), so start with 5,000 entries or fewer; the voice key, VoiceOver, iPad, a gloss table on a real phone, and updating from an older build are untried on a real iPhone.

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
