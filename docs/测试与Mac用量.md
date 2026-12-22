# 测试与 Mac 用量

2026-12-20 定的规则（机主同意）。目的：只在需要的时候占用 Mac，免费 Mac 也一样。

## 为什么要定规则

2026-11-29 到 12-20，GitHub Mac 一共跑了约 1,070 小时：

| 用在哪 | 小时 | 占比 |
|---|---|---|
| 模拟器端到端测试（e2e） | 1,010 | 94% |
| 其中：通过的 | 613 | 57% |
| 其中：失败或取消、白跑的 | 398 | 37% |
| 编译 CI | 58 | 5% |
| 签名、发布 | 2 | 0.2% |

- 每推一次代码都自动跑全套 e2e：20 天 91 轮，平均每天 4.5 轮。
- 一轮 14 个任务，每个占一台 Mac 58–77 分钟，一轮约 15 小时 Mac 时间。
- 898 次任务里 344 次是重跑，有的同一个任务重跑到第 5 次。12 月 18 日免费 Mac 出故障，一天白跑了 177 小时。
- 仓库公开，所以没扣钱（按标价 12 月 1–20 日约 $3,017）。私有仓库或付费 Mac 这样跑负担不起。

## 规则

1. **e2e 只在要发版时手动跑。** 推代码只跑 CI（编译和单元测试），e2e 不再在 CI 之后自动启动。
2. **发版时只跑这几个任务**（约 5 台 Mac、约 5 小时）：
   - 打字测试 1 遍（`simulator (1)`）和卡死压力测试（`simulator (stress)`）
   - 完全访问开关测试（`lifecycle`）
   - 截图对比：普通 iPhone（`standard`）和 iPhone Duo（`duo`）
   - 数据迁移的三段（`migration (a/b/c)`）只在改到迁移代码时才跑：`keyboard/RimeDataMigration.swift`、`common/ClipboardStore.swift`、`keyboard/KeyboardViewController.swift` 里搬数据的部分，或 `appium/tinypy/test_migration_faults.py`。跑的时候三段都必须通过。
   - 其他（`simulator (2/3)`、`wave13`、`largest`、`smallest`、`duo-inner`）需要时单独点名跑。
3. **出故障最多重跑 2 次。** 任务跑了之后失败，最多重跑 2 次；还不行就停下查原因，不再整轮重来。排队没分到 Mac、0 步就被取消的任务不占 Mac 时间，可以重排，最多 5 次。
4. **付费 Mac**：只有 `xcode-27-xlarge` 装了 Xcode 27，标价 $0.102/分钟。只给单个任务用（用 `runner` 输入），整轮不用。机主定的上限是 $10，所以单次最多约 85 分钟，到点自动取消。

5. **先上真机，再公开**（2026-12-22）。`device-ipa` 只装到登记过的测试 iPhone，只要求 CI 通过，不等模拟器测试；在真机上打过字、查过新功能，再发 TestFlight 公开版。TestFlight 和正式包的检查不变，仍要 1 遍打字测试。

6. **模拟器用 iOS 27.2（Xcode 27.2），Duo 用 iOS 27.1**（2026-12-22）。GitHub 的 Mac 系统镜像 20261216.0451 里，iOS 27.0 模拟器一开机就把免费 Mac 占满（负载 400 以上），测试全部超时，和 TinyPY 无关（[runner-images 15553](https://github.com/actions/runner-images/issues/15553)）。27.2 和 27.1 开机后 10–20 分钟会降下来，所以每次开机后先等负载降下来再开始（`wait_until_calm`）。以后再遇到大批超时，先看日志里的 `Mac load`，再查代码。
7. **只改测试时不用重跑全套。** 测试本身有错、app 没变时，只提交 `appium/` 和 `e2e.yml` 的修改，用 `screens_roles` 或 `typing_attempts` 单独重跑没过的那一项，发版时把两个运行号一起填进 `e2e_run_ids`。检查要求每个运行里任务齐全，所以还要用 `waive_reason` 写清哪一项在哪个运行里通过；没有任何运行通过的任务不能这样写。

## 怎么跑

发版（CI 通过后）：

```
gh workflow run e2e.yml -R tinypy-ios/tinypy-ios-app --ref tinypy -f ci_run_id=<CI 运行号>
```

- 改了迁移代码：加 `-f migration=true`
- 只跑一个打字测试：`-f typing_attempts='[1]'`
- 只跑 Duo 截图：`-f screens_roles='["duo"]'`
- 单个任务用付费 Mac：加 `-f runner=xcode-27-xlarge`（注意上限）

发版检查（`release.yml` 的 `check-release-inputs`）认的就是上面这一套：1 遍打字、压力测试、`lifecycle`、`standard` 和 `duo` 截图；运行里有迁移任务时，三段也都要过。免费 Mac 跑不了的必需任务要用 `waive_reason` 放行时，写明是谁决定的、为什么、用什么代替；机主对某一版的同意不沿用到下一版。
