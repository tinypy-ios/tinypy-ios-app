English
|
[中文](README.zh-CN.md)

# TinyPY for iPhone

TinyPY is a standalone Simplified Chinese Pinyin keyboard. It brings TinyPY’s English glosses and candidate deletion and recovery to iPhone, plus a hold-to-talk voice key.

**Install (beta):** Install Apple’s TestFlight from the App Store, then open the [TinyPY public test link](https://testflight.apple.com/join/Js2aVv2V) on the iPhone and tap Accept, then Install. No device registration or Developer Mode is needed. Add **TinyPY 拼音** in Settings → General → Keyboard → Keyboards. Full Access is optional: typing, deleting and restoring words, and turning glosses on or off from the keyboard all work without it. It is needed only for the voice key and for importing or editing personal glosses in the app; with it on, the keyboard shares its dictionary, deletion records, and settings with the app.

On iPhones without a Home button, iOS draws a globe key at the lower left and a microphone (Apple dictation) at the lower right below every third-party keyboard. No third-party keyboard can remove or move them. Tap the globe to switch to the next keyboard; long-press it to pick from the list.

This beta is 2.1.4 (4801). **关于 TinyPY** shows commit `947eef7`. Its results on iOS 27 simulators:

- All 14 simulator jobs passed on 947eef7 (e2e 48978008272): typing on three iPhones, the keyboard lifecycle, migration from older builds, and the screens of iPhone 18 Pro Max, iPhone 17, iPhone 17e and both iPhone Duo screens. The keyboard did not crash once. On the first try 3 jobs failed because the test Mac was overloaded (twice iOS stopped the app in the background); they passed on the rerun.
- Keyboard memory while typing in Messages peaked at 53.3–55.6 MiB (our budget is 60). With a 20,000-entry personal gloss table it was 48.8 MiB after 300 characters; 4301 used 46.2 MiB with 5,000 entries.
- A key pressed as soon as TinyPY's keys appear in a newly opened field landed in that field 10 times out of 10.
- After a long-press delete, 已删除「苹果」 appeared right away on every screen size and stays for 2 seconds.

A personal gloss table saved by 3801 or 4301 keeps working after the update without re-importing (open TinyPY once). Updating from 4301 or earlier has yet to be tested on an iPhone, so whether settings and deletion records carry over is still open. Builds 3801 and 4301 were about 384 MB (3401 was about 44 MB; our own CI-built package, TestFlight may show a slightly different figure) because of the grammar model, which this build also carries, so use Wi-Fi. TestFlight keeps 4301 under Previous Builds.

- Changed since build 4301:
  - Personal gloss tables can again hold 20,000 entries and 1 MiB, as in 3801. The keyboard reads only what it needs from the table, so a big table costs little memory (20,000 entries used about 3 MiB more than 5,000). An import over the limit keeps the first entries that fit, and the 自定义释义 page shows how many were kept; the whole table is never switched off.
  - A key pressed as soon as the keys appear goes into the field that just opened (10 of 10 on the simulator). If you switch to another field in that first instant, that key can still be lost or, rarely, land in the new field. The keyboard shows letters first and switches to the number or symbol layout as soon as it knows the field needs it.
  - VoiceOver: Space, Return, Delete and TinyPY’s own globe key can be found anywhere on the key, and a double-tap presses them.
  - Expanded candidates show only whole rows, so the last row’s English gloss is no longer cut off. Glosses in dark mode and the faded 「TinyPY 拼音」 label on the space bar are easier to read.
  - After a long-press delete, 已删除「…」 now stays for 2 seconds (4301: about 1.2 s), long enough to read.
  - If saving a deletion fails, the candidate strip says 「没删掉，请再长按一次」 instead of 「已删除」.
  - Ranking: on 520 everyday sentences the first candidate is right for 439 (4301: 425, 3801: 410, no model: 370), and sentences the model made worse than no model fell from 26 to 7. On 216 new sentences not used for tuning, 125 are right (4301: 120) and 2 are worse than no model (4301: 13). 我今天在家待着 and 我们买好票再出门 now come first. Some got worse: 你还有几站到家 was right on 4301 and now comes first as 你还游击战到家; against 4301, 30 of the 520 sentences became right and 16 became wrong (12 and 7 on the 216 new ones).
  - Voice key: the relay access key is no longer built into the app. On first use each phone gets its own credentials from the relay; access tokens are short-lived and renew automatically. Each device has its own daily voice allowance, and the relay has a total daily allowance. The first recognition after updating may take a little longer. If 「每日语音额度已用完」 appears, voice works again after midnight Beijing time.
  - App home page: with Full Access off, the greyed gloss switches read 「开 · 在键盘里改」 or 「关 · 在键盘里改」 (glosses can still be turned on or off from the keyboard’s long-press 中/英 menu), and the part-of-speech switch reads 「需完全访问」 or 「先开释义」.
- Changed since build 3801 (already in 4301):
  - The grammar model's settings were first tuned. On 520 everyday sentences, first-candidate hits went from 410 (3801) to 425. 我想去买东西 and 不好意思我迟到了 are right again.
  - After a long-press delete the candidate strip shows 已删除「…」 for a little over a second.
  - Keys pressed while the keyboard is still appearing are queued and replayed once it is ready. Hiding the keyboard no longer reads the text field.
  - The last row of glosses in the expanded candidates no longer touches the edge.
  - 4301 set a lower personal gloss limit than 3801; this build restores the 3801 limit.
- Changed since build 3401 (already in 3801):
  - The space bar reads **TinyPY 拼音** or **TinyPY English**, so you can tell which keyboard is on; the label dims after about 2.5 s and hides while you compose.
  - Long-press the 中/英 key for a menu item that turns the English gloss line off or on, without Full Access.
  - A grammar model (wanxiang LTS, pinned to the 2026-12-06 copy) ranks multi-word phrases and sentences better. See "Changed since build 4301" for the ranking numbers. Single words keep the same first page; the first page holds at most one emoji, never in places 1 or 2.
  - Hold the TinyPY mic left of the space bar and speak when you see 「正在听」. Release to insert the text. Stay in the same text field until the text appears: the result goes into whichever field is active when recognition finishes. The mic at the bottom right is Apple dictation. To use TinyPY voice, enable Full Access and allow microphone access in the app. You can hide the TinyPY mic under 语音输入 in the app. If the keyboard cannot record, TinyPY opens the app to record and you return with the link at the top left. Only the switch and the hold-to-talk status were tested, on simulators.
  - Audio is held briefly in memory. When the app records, it also writes a temporary audio file and deletes it after recognition or cancellation. Audio goes through a relay to a Google model for transcription. The server side was outside this app review.
  - New icon (a cobalt 拼 seal) and a polished app and keyboard: one status row, 开/关 beside switches, whole-cell candidates, a 3-column expanded grid, a split 中/英 label.
  - The remaining crash at keyboard appearance (a read of the text field just before the keyboard appears, crashing inside the system's own code; once in about 390 recorded appearances of 3401 on the simulator) is avoided by reading the text field only after the keyboard has appeared. No keyboard crash in the three simulator test runs since, through 4301; at the old rate that does not prove it is gone.
  - iPhone Duo (the foldable): the keyboard now sizes itself by the screen it is shown on. On the inner screen it could be measured against the cover screen and taken for a phone on its side, which gave a short candidate strip, small text and keys over the strip. When iOS shows no globe key, the keyboard draws its own. From 4801 both the cover and inner screens are tested on the simulator; not yet on a real phone.
  - Memory in simulator typing tests (no gloss table imported): about 35 MiB at start, about 52 MiB after 150 sentences, and at most 56.8 MiB after typing on in Messages, against our own budget of 60 MiB.
- Still open: in a number or URL field the letters layout shows first and switches once the field type is known, and the return key label can lag; after the keyboard process is killed the system keyboard comes up, and on the simulator TinyPY did not return by itself within 60 s, but hiding the keyboard and tapping the field again brought it back in 2 s (one measurement); a few homophone errors remain in sentence ranking; VoiceOver, iPad, and personal gloss tables are still untested on physical devices.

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
