English
|
[中文](README.zh-CN.md)

# TinyPY for iPhone

TinyPY is a standalone Simplified Chinese Pinyin keyboard. It brings TinyPY’s English glosses and candidate deletion and recovery to iPhone, plus a voice key, multi-device sync and a 简/繁 switch.

**Install (beta):** Install Apple’s TestFlight from the App Store, then open the [TinyPY public test link](https://testflight.apple.com/join/Js2aVv2V) on the iPhone and tap Accept, then Install. No device registration or Developer Mode is needed. Add **TinyPY 拼音** in Settings → General → Keyboard → Keyboards. Full Access is optional: typing, deleting and restoring words, switching 简/繁, and turning glosses on or off from the keyboard all work without it. It is needed for the voice key, multi-device sync, key vibration, the keyboard toolbar, and importing or editing personal glosses (and app-side settings) in the app; with it on, the keyboard shares its dictionary, deletion records, and settings with the app.

On iPhones without a Home button, iOS draws a globe key at the lower left and a microphone (Apple dictation) at the lower right below every third-party keyboard. No third-party keyboard can remove or move them. Tap the globe to switch to the next keyboard; long-press it to pick from the list.

**This build (2.1.5 (7101), 24 December 2026, commit `129d2e1`), changed since 2.1.4 (6503):**

- Fixed: force-closing the app in use while the keyboard is open made iOS end the keyboard about one time in three. It now closes its word store before it is suspended. On an iPhone Duo: 9 crashes in about 29 closings before, none in about 35 now.
- Fixed: the keyboard kept 2 to 3 MiB for every newly started app it was used in. Past a limit it now restarts itself while it is hidden.
- The globe on the iPhone Duo's switch key is as large as Apple's.
- Tested on the owner's iPhone Duo (cover screen): 32 everyday sentences, first candidate right in 29, all 689 key presses answered, keyboard memory peak 30.3 MiB. Voice, sync, vibration, 简/繁 and iPad have not been tried on a real device.
- Tested on simulators: typing, stress, the Full Access switch, and the standard iPhone and iPhone Duo screen checks all passed; the Duo check needed one rerun because the test let go of the voice key too early.

**2.1.4 (6503), 22 December 2026, commit `7fc6e4e`, changed since 2.1.4 (5601):**

- New: Apple dictation route alongside Google recognition (runs on-device when offline Mandarin is available, otherwise may use Apple’s servers; tap the voice key, speak, tap 完成并插入; 撤销语音 appears only when the text was actually inserted; hold-to-talk exists only with Google); voice hotwords, filler-word cleanup and optional AI polish (all apply to both Google and Apple dictation); sync with TinyPY on Windows and Android; key vibration; 简/繁 switching (available in normal text fields from the long-press menu on 中／英, plus an extra one-tap button if you turn on the keyboard toolbar); iPad support. Settings are on the home screen under 语音输入, 多设备同步 and 更多 → 键盘手感. Voice, sync, key vibration, the toolbar and editing glosses in the app need Full Access; voice also needs the microphone (and Apple dictation also needs speech recognition).
- Privacy: typing and English glosses are handled on the phone and never sent to any external server. With multi-device sync on, your user dictionary, deletion and recovery records, custom phrases, and voice hotwords are sent to your own LAN or Tailscale server (otherwise they stay on the phone). With Google recognition, the recording and anonymous per-device install credentials go through the relay server to Google for transcription. Voice hotwords leave the phone only with AI polish or multi-device sync (to your own server), never with Google voice recognition.
- Better: keys dim if the keyboard is still getting ready; 4,608 unsuitable suggestion pairs removed; 478 everyday phrases added; long candidates in the expanded grid are easier to tell apart. The voice key stays off by default until real-iPhone recording has worked (anyone who already set the switch keeps their choice); when turned on, builds with a relay default to Google recognition, with Apple dictation as the other option (and the only option without a relay).
- Fixed: the globe key stopped working after switching to another keyboard and back (5601 has this too); typed or pasted text could land in the previous field after a field change; a quick Space tap was lost while the phone was busy; a slow Backspace tap deleted nothing; swiping the recorder away left it recording.
- Tested on the owner's iPhone Duo (cover screen): 32 everyday sentences in one go, first candidate right in 29; the globe key 13 times out of 13; keyboard memory peak 55.0 MiB. The new features have not been tried on a real iPhone.
- Tested on simulators: typing, the expand/collapse stress check, the Full Access lifecycle, the iPhone 17 and iPhone Duo screens, and the three upgrade parts all passed on this build (e2e 50962366063; the iPhone 17 screens in 51005180232, after two faults in the test itself were corrected).
- Known problem (fixed in 2.1.5): force-closing the app in use while the keyboard is open can make iOS end the keyboard; its next opening is a little slower.

Before that: 2.1.4 (5601). **关于 TinyPY** shows commit `6b05d41`. Changed since 5201:

- **iPhone Duo candidate taps:** on the Duo the top ~20 pt of a keyboard takes no touches, so the upper half of a candidate (where the characters are) could not be tapped. On the Duo only, the keyboard is now 18 pt taller and the candidates sit below that band. On a real Duo every height of a candidate now takes a tap (18 of 18; before, 0 of 12 in the top 16 pt). Other iPhones are unchanged.
- Candidates, symbols and the expanded-grid actions take their touches through the same recognizer as the keys.
- Next-word suggestions block vulgar, sexual, illness and political words as far as we have checked, but the table is large and an unsuitable word can still appear; long-press 中／英 to turn them off.
- Tests: on simulators only one typing run and the iPhone Duo screens ran, both passed; lifecycle, expand/collapse stress, upgrade and other screen sizes were not run (free test Macs have hung in the simulator since 17 December; waived by the owner). Real iPhone: on an iPhone Duo cover screen (iOS 27.2.1), updated over 5201, typing, tapping candidates, deleting and restoring a word and Return all worked; keyboard memory peaked at 50.4 MiB. A regular-size iPhone and the Duo's inner screen were not tried on a device.

Results of the previous beta, 5201 (`d147274`), on iOS 27 simulators:

- All 14 simulator jobs passed on d147274 (e2e 49053919768): typing on three iPhones, the keyboard lifecycle, migration from older builds, and the screens of iPhone 18 Pro Max, iPhone 17, iPhone 17e and both iPhone Duo screens. The keyboard did not crash once. Some typing jobs were failed by the test Mac, not by typing: while its CPU was fully busy, iOS force-quit the main app sitting in the background (the app itself used 3–5% CPU); the typing test itself passed each time. One screen job timed out once on the slow machine and passed on the rerun.
- Keyboard memory while typing in Messages peaked at 51.1–56.3 MiB (our budget is 60; 4801: 53.3–55.6). With a 20,000-entry personal gloss table it was 48.6 MiB after 300 characters (4801: 48.8 MiB; 4301 used 46.2 MiB with 5,000 entries).
- A key pressed as soon as TinyPY's keys appear in a newly opened field landed in that field 5 times out of 5. Switching to another field and pressing at once landed in the new field 5 times out of 5.
- After a long-press delete, 已删除「苹果」 appeared 0.23–0.67 s after the tap on every screen size and stays for 2 seconds.

A personal gloss table saved by 3801, 4301 or 4801 keeps working after the update without re-importing (open TinyPY once). Updating from 4801 or earlier has yet to be tested on an iPhone, so whether settings and deletion records carry over is still open. Builds 3801, 4301 and 4801 were about 384 MB (3401 was about 44 MB; our own CI-built package, TestFlight may show a slightly different figure) because of the grammar model, which this build also carries, so use Wi-Fi. TestFlight keeps 4801 under Previous Builds.

- Changed since build 4801:
  - Ranking: when you type whole sentences, everyday phrases and sentence-final particles are less likely to come out as wrong characters with the same sound. 你还有几站到家, 这碗面不要放葱, 你把地址发给我吧 and 你那边下雨了吗, which used to go wrong, now come out right, and common sentences such as 我今天在家待着 and 我们买好票再出门 stay first. On 520 everyday sentences the first candidate is right for 451 (4801: 439, 4301: 425), and every sentence 4301 got right is right again. On 216 sentences not used for tuning, 132 are right (4801: 125); on a new set of 180 sentences written after tuning, 141 (4801: 136). Some got worse: 我不该这么晚才告诉你 was right on 4801 and now comes first as 我不该这么玩才告诉你; 7 of the 520 sentences are like that.
  - 4801's install package left out a small list of everyday phrases by mistake; this build includes it.
  - Keys pressed as the keyboard appears: letters, punctuation or Return pressed while the keyboard is still appearing, in the same text field, are typed in order once the field is confirmed. If you switch to another field, hide the keyboard, or iOS reports that the field changed before the keyboard has recognised the field, that key is dropped: better to miss one key than to type into the wrong field.
  - Voice key: recognised text is filled in automatically only in the field where you started speaking. If you switched to another field meanwhile, the text is not dropped in there; the candidate strip shows 「插入：…」, tap it to insert, and closing the keyboard discards it. Hiding the keyboard or turning off the voice key while you speak or during recognition cancels the in-keyboard recognition at once.
  - Voice errors now tell apart no network, service temporarily unavailable, today's allowance used up, and invalid authorisation (then the old credentials are cleared and registration is retried once). After a notice, just start typing: the candidate strip comes back at once, with no 5-second wait.
  - When a personal gloss import goes over the 20,000-entry or 1 MiB limit, the result line lists separately how many entries were imported, how many replaced, how many lines skipped, and how many were left out over the limit. If the file is too large to read to the end, it says so.
  - App home page with Full Access off: it no longer shows old state from the shared file as the keyboard's current state. 「显示英文释义」 says to view or change it in the keyboard, 「显示词性」 says Full Access is needed to view or change it, and the toolbar and voice key show the saved switch and the permission that is missing.
  - With the app in the background, the home page no longer refreshes every second, which saves a little battery.
- Changed since build 4301 (already in 4801):
  - Personal gloss tables can again hold 20,000 entries and 1 MiB, as in 3801. The keyboard reads only what it needs from the table, so a big table costs little memory (20,000 entries used about 3 MiB more than 5,000). An import over the limit keeps the first entries that fit, and the 自定义释义 page shows how many were kept; the whole table is never switched off.
  - A key pressed as soon as the keys appear goes into the field that just opened. The keyboard shows letters first and switches to the number or symbol layout as soon as it knows the field needs it.
  - VoiceOver: Space, Return, Delete and TinyPY’s own globe key can be found anywhere on the key, and a double-tap presses them.
  - Expanded candidates show only whole rows, so the last row’s English gloss is no longer cut off. Glosses in dark mode and the faded 「TinyPY 拼音」 label on the space bar are easier to read.
  - After a long-press delete, 已删除「…」 now stays for 2 seconds (4301: about 1.2 s), long enough to read.
  - If saving a deletion fails, the candidate strip says 「没删掉，请再长按一次」 instead of 「已删除」.
  - Ranking: on 520 everyday sentences the first candidate is right for 439 (4301: 425, 3801: 410, no model: 370), and sentences the model made worse than no model fell from 26 to 7. On 216 new sentences not used for tuning, 125 are right (4301: 120) and 2 are worse than no model (4301: 13). From 4801, 我今天在家待着 and 我们买好票再出门 come first. Some got worse: 你还有几站到家 was right on 4301 and 4801 put 你还游击战到家 first; against 4301, 30 of the 520 sentences became right and 16 became wrong (12 and 7 on the 216 new ones).
  - Voice key: the relay access key is no longer built into the app. On first use each phone gets its own credentials from the relay; access tokens are short-lived and renew automatically. Each device has its own daily voice allowance, and the relay has a total daily allowance. The first recognition after updating may take a little longer. If 「每日语音额度已用完」 appears, voice works again after midnight Beijing time.
- Changed since build 3801 (already in 4301):
  - The grammar model's settings were first tuned. On 520 everyday sentences, first-candidate hits went from 410 (3801) to 425. 我想去买东西 and 不好意思我迟到了 are right again.
  - After a long-press delete the candidate strip shows 已删除「…」 for a little over a second.
  - Keys pressed while the keyboard is still appearing are queued and replayed once it is ready. Hiding the keyboard no longer reads the text field.
  - The last row of glosses in the expanded candidates no longer touches the edge.
  - 4301 set a lower personal gloss limit than 3801; this build restores the 3801 limit.
- Changed since build 3401 (already in 3801):
  - The space bar reads **TinyPY 拼音** or **TinyPY English**, so you can tell which keyboard is on; the label dims after about 2.5 s and hides while you compose.
  - Long-press the 中/英 key for a menu item that turns the English gloss line off or on, without Full Access.
  - A grammar model (wanxiang LTS, pinned to the 2026-12-06 copy) ranks multi-word phrases and sentences better. See "Changed since build 4801" for the ranking numbers. Single words keep the same first page; the first page holds at most one emoji, never in places 1 or 2.
  - Hold the TinyPY mic left of the space bar and speak when you see 「正在听」. Release to insert the text. The mic at the bottom right is Apple dictation. To use TinyPY voice, enable Full Access and allow microphone access in the app. You can hide the TinyPY mic under 语音输入 in the app. If the keyboard cannot record, TinyPY opens the app to record and you return with the link at the top left. Only the switch and the hold-to-talk status were tested, on simulators.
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
