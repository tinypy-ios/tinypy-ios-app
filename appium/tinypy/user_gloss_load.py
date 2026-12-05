"""Fixtures and evidence for importing a personal gloss table on a fresh simulator."""

from __future__ import annotations

import base64
import codecs
import hashlib
import json
import re
import signal
import time
import zlib
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from appium.webdriver.webdriver import WebDriver
    from selenium.webdriver.remote.webelement import WebElement

    from tinypy.simulator import Simulator


FILENAME = "user_english_gloss.tsv"
MAX_ENTRIES = 20_000
MAX_BYTES = 1024**2
LARGE_BYTES = MAX_BYTES - 512
LIMIT_MESSAGE = "导入后不能超过 20,000 条或 1 MiB"
LOAD_SECONDS = 810
LOOKUP_SECONDS = 15
WORKLOAD_HAN = 100
WORKLOAD_SECONDS = 280
FULL_ACCESS_ID = "TinyPYHome-FullAccessStep"
CHECK_ACCESS_ID = "TinyPYHome-CheckFullAccess"
CANCEL_CHECK_ID = "TinyPYHome-CancelAccessCheck"
USER_GLOSS_ID = "TinyPYHome-UserGloss"
GLOSS_ADD_ID = "TinyPYUserGloss-Add"
GLOSS_IMPORT_FILE_ID = "TinyPYGlossImportFile"
GLOSS_IMPORT_INBOX_ID = "TinyPYGlossImportInbox"
GLOSS_IMPORT_RESULT_ID = "TinyPYGlossImportResult"
GLOSS_ERRORS = (
    LIMIT_MESSAGE,
    "读不到导入文件，稍后再试",
    "读不到释义表，稍后再试",
    "没存好，再试一次",
)
BLANKS = " \t\r\n\v\f"
HAN_WORD = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,4}\Z")
ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
HAN_DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")
SHIPPED_GLOSSES = (
    Path(__file__).resolve().parents[2] / "tinypy/rime-config/data/english_gloss.tsv"
)
SEED_WORDS = (
    "苹果",
    "时间",
    "中国",
    "事件",
    "电脑",
    "问题",
    "研究",
    "发展",
    "你好",
    "语言",
    "文字",
    "手机",
    "键盘",
    "输入",
    "方法",
    "软件",
    "朋友",
    "系统",
    "记忆",
    "测试",
)
READING_ROWS = (
    ("重庆", "CHONG QING"),
    ("便宜", "PIAN YI"),
    ("朝阳", "CHAO YANG"),
    ("一行", "YI HANG"),
    ("血泊", "XUE PO"),
    ("单于", "CHAN YU"),
    ("还钱", "HUAN QIAN"),
    ("降落", "JIANG LUO"),
    ("会计", "KUAI JI"),
    ("音乐", "YIN YUE"),
)
# Membership bits for the first 16,000 two-to-four-Han keys in SHA-256 order
# from SHIPPED_GLOSSES. Checked against base/ext/8105 in the cleaned TinyPY 2.1.4
# pack (rime-ice 927e1cf1). The gloss list alone contains words Rime does not offer.
# Keeping just the bits lets the fixture use real dictionary keys without bundling
# a second copy of the dictionary or fetching anything at runtime.
WORD_POOL_SHA256 = "018aa3a29716ba56006080e0c9f58d486f5adf75ad458b7c37545c65fe03289b"
DICTIONARY_MEMBERSHIP = (
    "eJwllc+uY0cRhx+BR8gTQFaIFbqPMEt28YIFi4jcBRouwWPXI7CMUACvWKCR4hVYyZXdDzBSzibEAse3FohYE2OX"
    "iLH72n2qPlRn2nLr2Ke7q+r3p5rN0vgYsOunaoo1QjDqS8yjVCbgOCDQ0YmR42fwhLpAgfrD/KvtKnpvPwg4jZHH"
    "A6xX+UJglYdsRrTXEP6+j6QdqrC9jbtPceqwqnRRgmbFatvhHQQSlN8A0ZmgcIWP7mEJ/PeGlOGxbDPMLqeulFOu"
    "u/s+fz+BlSX+FUftcGNNn6WAZ40hTRiVrMHbCTjwbAHcEzvrCdgaIqtvFBmZSlaRm+t2h8foVizXBGc8X7KIcTdh"
    "ga7ylE1pLXcomzKWguG8qc0pjkruzKFGuarPBFronPVtTFy/mEe0ldjZdY+31breMY2Lo/HL1vluVfjE8fDWlHL7"
    "TAvwU11j06TCaYw51JNVJVBe8KIQx0kBk2WB1hCjmjzesqbgyMxJJgp75lT6O/PqR0rFI5R9TeqrlhLBifjt6Zi8"
    "vRt2+iQGAnLJjVdtPU7SvqjIfFhl/xwRr2PmMqolSoEejCbKt+3i+LZPDSiNgk5t/BO2mY2uRDwYtTP6BHUnI7gR"
    "e/bliNA5Hf+6X/EBszmPUITq1BYT//dCMZCLTBpmpJYnjNhYKBdmbTdeIofUi7+AOVFomRVBRQeurcssxmgEtyJX"
    "eAzFxc6gHTFpg3iHmWbm/G+QQirFqbs6QB3DWU/tfMA8y5TmcJeOojc+z2ChwMOw96P0DEE8L9uMCcbFL9B/WR3K"
    "Zbw66l/TqTA3Xw/S7Z26iJp2hEdDqIkOPBi1x1hcua2rJ9Fc+ZApidPHfPbdxn6Or2/y+6C5Sn95R6MbdlVaX36k"
    "xmVGoy40zVq+T92ywngSNgmb8je8beK+1B+jLJz6x/9cGSBXfX/IChhJjF1w5CGI1WmgC5M31D8l5Bl6LbvUYfOH"
    "RCFMsMquEry2DN9ANOtUBrOeMJt9w+7b0+tEuSC20dTSP9g2bmlLWHr/uUF5puFcj/i+nsFiaGda8HgPuW91Xrtp"
    "FKfu1Qv3Vega25ipr6RuqftSzUpS9dSCg1ctx4JZd/wDhYcNtbZCaZJGbJoxEd336+/qYPgJXDDlUYTicmiDW9H7"
    "wXsoYlbWZVoRjbbslaIcmO5lOpC6DmGRbB8yB7iraWbqNnmFZa9NvwRWfpe6HtTM4jYSGHe9ya+Hjp6RGucOfIvL"
    "4pBqSwHndIKrVTpaC5PH49/3asOegBc1+6rizeNCnz7OCKVW9WzHX1H1kI1EWGdFxz8HPJeBhgFqaSf0UOCDhkt7"
    "mOV1A3vxaBze5ioZskgqNyMi9hsLH83HheljW20J3vhLawIyeClaH6QyCjzMXg3cPOsxW/wc2npvjLKnBL6m5qdm"
    "ZppThGYvTp29uEYUTBeJgkheC9m7X5GREuHLhh2/gtirqUQTwRfcWd4yjSv6dfDsb3k79qW2Sm0+z+5zlrb33xUY"
    "nX5hZ/Wpzh7YrX2pyl+cZjpcZwlvIXgnLt5ryuVrr4OP5+fsGZU5O82L7uVoqDa/9mHIKSZ+B9ui0f0f1Cjsag=="
)


@dataclass(frozen=True)
class Row:
    word: str
    reading: str
    gloss: str
    english: bool = False

    def key(self) -> tuple[bool, str, str]:
        return self.english, self.word, self.reading

    def line(self) -> bytes:
        fields = (
            ("en", self.word, self.gloss)
            if self.english
            else (self.word, self.reading, self.gloss)
        )
        return "\t".join(fields).encode("utf-8")


def read_rows(
    data: bytes, *, preserve_other: bool = False
) -> tuple[list[Row], int, list[bytes]]:
    """Mirror UserGlossTable initialization, including its byte-exact key order."""
    lines = data.removeprefix(codecs.BOM_UTF8).split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    latest: dict[tuple[bool, str, str], Row] = {}
    skipped = 0
    other = []
    for raw in lines:
        raw = raw.removesuffix(b"\r")
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError:
            if preserve_other:
                raise
            skipped += 1
            continue
        fields = line.split("\t", 3)
        if len(fields) == 3 and not line.startswith("#"):
            first, second, gloss = (field.strip(BLANKS) for field in fields)
            if first and second:
                row = (
                    Row(second, "*", gloss, english=True)
                    if first.lower() == "en"
                    else Row(
                        first,
                        re.sub(r"[ \t\r\n\v\f]+", "_", second.translate(ASCII_LOWER)),
                        gloss,
                    )
                )
                latest.pop(row.key(), None)
                latest[row.key()] = row
                continue
        skipped += 1
        if preserve_other and line.strip(BLANKS):
            other.append(raw)
    return list(latest.values()), skipped, other


@dataclass(frozen=True)
class Receipt:
    imported: int
    replaced: int
    skipped: int
    merged_entries: int
    merged: bytes

    @property
    def accepted(self) -> bool:
        return self.merged_entries <= MAX_ENTRIES and len(self.merged) <= MAX_BYTES

    @property
    def label(self) -> str:
        if not self.accepted:
            return LIMIT_MESSAGE
        return (
            f"导入 {self.imported} 条，替换 {self.replaced} 条，跳过 {self.skipped} 行"
        )

    def record(self) -> dict:
        return {
            "imported": self.imported,
            "replaced": self.replaced,
            "skipped": self.skipped,
            "merged_entries": self.merged_entries,
            "merged_bytes": len(self.merged),
            "accepted": self.accepted,
            "label": self.label,
        }


def expected_receipt(source: bytes, stored: bytes = b"") -> Receipt:
    incoming, skipped, _ = read_rows(source)
    existing, _, other = read_rows(stored, preserve_other=True)
    keys = {row.key() for row in incoming}
    kept = [row for row in existing if row.key() not in keys]
    merged = b"".join(
        line + b"\n" for line in (*other, *(row.line() for row in (*kept, *incoming)))
    )
    return Receipt(
        len(incoming),
        len(existing) - len(kept),
        skipped,
        len(kept) + len(incoming),
        merged,
    )


@cache
def dictionary_words() -> tuple[tuple[str, str], ...]:
    words = set()
    with SHIPPED_GLOSSES.open(encoding="utf-8") as source:
        for line in source:
            word = line.split("\t", 1)[0]
            if HAN_WORD.fullmatch(word):
                words.add(word)
    pool = sorted(
        words, key=lambda word: (hashlib.sha256(word.encode()).digest(), word)
    )[:16000]
    digest = hashlib.sha256("\n".join(pool).encode()).hexdigest()
    if digest != WORD_POOL_SHA256:
        raise ValueError(
            "The shipped vocabulary changed; verify the fixture against its Rime pack"
        )
    mask = zlib.decompress(base64.b64decode(DICTIONARY_MEMBERSHIP))
    seeded = [(word, "*") for word in SEED_WORDS] + list(READING_ROWS)
    used = {word for word, _ in seeded}
    return (
        *seeded,
        *(
            (word, "*")
            for i, word in enumerate(pool)
            if word not in used and mask[i // 8] & (1 << (i % 8))
        ),
    )


@dataclass(frozen=True)
class Probe:
    word: str
    pinyin: str
    gloss: str
    should_show: bool = True


@dataclass(frozen=True)
class Fixture:
    name: str
    data: bytes
    probes: tuple[Probe, ...] = ()


def english_row(index: int, tag: str) -> Row:
    digits = f"{index:05d}"
    size = "小" if tag == "small" else "大"
    # Separate strings exercise Lua's English values as well as its exact/lowercase keys.
    gloss = f"{size}型样表释义{digits.translate(HAN_DIGITS)}词"
    return Row(f"LoadTestTerm{digits}", "*", gloss, english=True)


def make_table(
    tag: str, chinese: int, english: int
) -> tuple[list[Row], tuple[Probe, ...]]:
    # These short glosses stay in the collapsed strip's accessibility value.
    probes = (
        Probe("苹果", "pingguo", f"{tag} orchard apple"),
        Probe("时间", "shijian", f"{tag} time sample"),
        Probe("中国", "zhongguo", f"{tag} china sample"),
        Probe("一行", "yihang", f"{tag} one row"),
        Probe("一行", "yixing", f"{tag} one row", should_show=False),
    )
    by_word = {probe.word: probe.gloss for probe in probes}
    en = [english_row(i, tag) for i in range(english)]
    keys = dictionary_words()[:chinese]
    lengths = [24 + i % 5 for i in range(len(keys))]
    if tag == "large":
        fillers = sum(word not in by_word for word, _ in keys)
        base_bytes = sum(len(row.line()) + 1 for row in en) + sum(
            len(word.encode()) + len(reading) + 3 + len(by_word.get(word, "x" * length))
            for (word, reading), length in zip(keys, lengths, strict=True)
        )
        extra, remainder = divmod(LARGE_BYTES - base_bytes, fillers)
        for i, (word, _) in enumerate(keys):
            if word not in by_word:
                lengths[i] += extra + (remainder > 0)
                remainder -= 1
    zh = [
        Row(
            word,
            reading,
            by_word.get(
                word, f"{tag} glossary {i:05d} generated test phrase example"[:length]
            ),
        )
        for i, ((word, reading), length) in enumerate(zip(keys, lengths, strict=True))
    ]
    return [*zh, *en], probes


@cache
def fixtures() -> tuple[Fixture, Fixture, Fixture]:
    small, small_probes = make_table("small", 1970, 995)
    # Start the duplicates with an obsolete value; the later rows carry the intended gloss.
    duplicates = small[:20]
    small[:20] = [
        Row(row.word, row.reading, "earlier glossary entry") for row in duplicates
    ]
    bad = [
        *(f"# comment {i}".encode() for i in range(5)),
        *([b""] * 5),
        b"invalid",
        b"two\tcolumns",
        b"four\t*\tgloss\textra",
        "中文\t*\tGBK row".encode("gbk"),
        "词语\t*\tGBK row".encode("gbk"),
    ]
    small_data = codecs.BOM_UTF8 + b"\r\n".join(
        [*(row.line() for row in (*small, *duplicates)), *bad, b""]
    )
    large, large_probes = make_table("large", 13334, 6666)
    large_data = b"".join(row.line() + b"\n" for row in large)
    over = large_data + english_row(6666, "large").line() + b"\n"
    return (
        Fixture("small", small_data, small_probes),
        Fixture("large", large_data, large_probes),
        Fixture("over", over),
    )


def home_screen(driver: WebDriver, simulator: Simulator) -> None:
    """Bring back the home screen from the text editor or the gloss list."""
    from selenium.common.exceptions import WebDriverException

    from tinypy import test_typing as typing

    typing.bring_to_front(driver, simulator.bundle_id)
    if typing.by_id(driver, typing.HOST_FIELD):
        typing.element(driver, "Cancel").click()
    for _ in range(4):
        if typing.by_id(driver, FULL_ACCESS_ID):
            return
        if typing.by_id(driver, GLOSS_ADD_ID):
            with suppress(WebDriverException):
                driver.back()
        else:
            driver.execute_script("mobile: swipe", {"direction": "down"})
        time.sleep(1)
    typing.element(driver, FULL_ACCESS_ID)


def home_access_state(
    driver: WebDriver,
    simulator: Simulator,
    expected: bool,
    *,
    evidence_prefix: str = "lifecycle-check",
) -> dict:
    from selenium.common.exceptions import TimeoutException

    from tinypy import test_typing as typing

    typing.bring_to_front(driver, simulator.bundle_id)
    title = (
        "".join(map(chr, (0x5B8C, 0x5168, 0x8BBF, 0x95EE, 0x5DF2, 0x5F00, 0x542F)))
        if expected
        else "".join(map(chr, (0x5B8C, 0x5168, 0x8BBF, 0x95EE, 0x672A, 0x5F00, 0x542F)))
    )
    value = (
        "".join(map(chr, (0x5DF2, 0x5B8C, 0x6210)))
        if expected
        else "".join(map(chr, (0x672A, 0x542F, 0x7528)))
    )

    def read_state(_):
        matches = typing.by_id(driver, FULL_ACCESS_ID)
        if not matches:
            return False
        item = matches[0]
        label = item.get_attribute("label") or ""
        current_value = item.get_attribute("value") or ""
        if title in label and current_value == value:
            return {"label": label, "value": current_value}
        return False

    # The app cannot read Full Access itself: after every return to the foreground
    # the home screen shows "pending" until the keyboard has run. Use the same path
    # a person would, the "Check Full Access" sheet, where TinyPY answers the probe.
    with suppress(TimeoutException):
        return {"path": "already-known", **typing.wait(driver, 4).until(read_state)}
    typing.element(driver, CHECK_ACCESS_ID, seconds=15).click()
    # On a slow runner the click itself took 16 s to return (run 46996377928): the sheet
    # had opened, TinyPY had answered and the sheet had closed again, with the home
    # screen already showing the right state. That is the result this check is after.
    opened = typing.wait(driver, 15).until(
        lambda _: (
            "sheet"
            if typing.by_id(driver, CANCEL_CHECK_ID)
            else ("answered" if read_state(None) else False)
        ),
        message="The Full Access check sheet did not open and the state stayed unknown",
    )
    if opened == "answered":
        return {"path": "check-sheet-closed-during-click", **read_state(None)}
    typing.dump_step(driver, f"{evidence_prefix}-{expected}")
    sheet_closed = lambda: not typing.by_id(driver, CANCEL_CHECK_ID)
    if not typing.select_tinypy(driver, done=sheet_closed):
        typing.dump_step(driver, f"{evidence_prefix}-{expected}-no-tinypy")
    typing.wait(driver, 30).until(
        lambda _: sheet_closed(),
        message="The Full Access check sheet stayed open",
    )
    return {
        "path": "check-sheet",
        **typing.wait(driver, 30).until(
            read_state,
            message=f"Home screen did not report Full Access {expected}",
        ),
    }


def open_user_gloss(driver: WebDriver) -> None:
    from tinypy import test_typing as typing

    for _ in range(5):
        links = typing.by_id(driver, USER_GLOSS_ID)
        if links:
            links[0].click()
            break
        driver.execute_script("mobile: swipe", {"direction": "up"})
    typing.element(driver, GLOSS_ADD_ID)


@dataclass(frozen=True)
class GlossInbox:
    inbox: Path
    archive: Path

    @classmethod
    def at(cls, simulator: Simulator) -> GlossInbox:
        from tinypy.simulator import simctl

        app_data = Path(
            simctl("get_app_container", simulator.udid, simulator.bundle_id, "data")
        )
        documents = app_data / "Documents"
        documents.mkdir(exist_ok=True)
        return cls(documents / FILENAME, documents / "user_english_gloss.imported.tsv")


def tap_import_inbox(
    driver: WebDriver, row: WebElement, *, include_errors: bool = False
) -> str | None:
    from tinypy import test_typing as typing

    row.click()
    if not include_errors:
        return typing.element(driver, GLOSS_IMPORT_RESULT_ID).get_attribute("label")
    # Swift gives store errors no ID. Read the alert text in the same list as the
    # successful receipt, including a limit rejection that leaves the inbox in place.
    labels = ", ".join(json.dumps(label, ensure_ascii=False) for label in GLOSS_ERRORS)
    predicate = f'name == "{GLOSS_IMPORT_RESULT_ID}" OR label IN {{{labels}}}'
    receipt = typing.wait(driver).until(
        lambda _: next(
            iter(typing.visible(driver, typing.AppiumBy.IOS_PREDICATE, predicate)),
            False,
        ),
        message="No receipt or error text appeared in 自定义释义",
    )
    return receipt.get_attribute("label")


class RecordDeadline(BaseException):
    """Escape Appium waits when a measurement exceeds its allotted wall time."""


@contextmanager
def time_limit(seconds: float, label: str) -> Iterator[None]:
    if not hasattr(signal, "SIGALRM"):
        yield
        return
    previous, interval = signal.getitimer(signal.ITIMER_REAL)
    if 0 < previous <= seconds:
        yield
        return

    def stop(_number, _frame):
        raise RecordDeadline(label)

    started = time.monotonic()
    handler = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, handler)
        if previous:
            signal.setitimer(
                signal.ITIMER_REAL,
                max(0.001, previous - (time.monotonic() - started)),
                interval,
            )


def error_line(stage: str, error: BaseException) -> str:
    detail = getattr(error, "msg", None) or str(error)
    return f"{stage}: {type(error).__name__}: {' '.join(detail.split())}"[:500]


def close_after_record(driver: WebDriver, artifacts: Path) -> None:
    """A lost session during the opt-in record cannot cause a teardown error."""
    errors = []
    try:
        with time_limit(25, "Appium teardown after gloss load"):
            try:
                (artifacts / "last-source.xml").write_text(
                    driver.page_source, encoding="utf-8"
                )
            except Exception as error:  # noqa: BLE001
                errors.append(error_line("save last source", error))
            driver.quit()
    except (Exception, RecordDeadline) as error:  # noqa: BLE001
        errors.append(error_line("close Appium after gloss load", error))
    if errors:
        path = artifacts / "user-gloss-load.json"
        with suppress(OSError, ValueError):
            record = (
                json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            )
            record.setdefault("errors", []).extend(errors)
            path.write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )


def file_data(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def file_evidence(data: bytes | None) -> dict:
    return {
        "present": data is not None,
        "lines": len(data.splitlines()) if data is not None else 0,
        "bytes": len(data or b""),
        "sha256": hashlib.sha256(data).hexdigest() if data is not None else None,
    }


def table_record(fixture: Fixture, receipt: Receipt) -> dict:
    return {
        "table": fixture.name,
        "input": file_evidence(fixture.data),
        "expected_receipt": receipt.record(),
        "shown_receipt": None,
        "receipt_matches": None,
        "lookups": [],
        "memory": {},
        "pids": {},
        "errors": [],
    }


def enter_pinyin(
    driver: WebDriver, pinyin: str, centers: dict[str, tuple[int, int]]
) -> None:
    from tinypy import test_typing as typing

    # Keep at most five sources in a request, with the established single-tap
    # hold and gap. Separate sources avoid the duplicate touches from one chain.
    for start in range(0, len(pinyin), 5):
        points = [centers[letter] for letter in pinyin[start : start + 5]]
        typing.tap_points_fingers(
            driver, points, hold=0.08, interval=0.28, delay="move"
        )


def focus_stock_host(driver: WebDriver, host: str, field: WebElement) -> WebElement:
    from selenium.common.exceptions import StaleElementReferenceException

    from tinypy import test_typing as typing

    bundle_id = "com.apple.MobileSMS" if host == "Messages" else "com.apple.mobilenotes"
    typing.bring_to_front(driver, bundle_id)
    try:
        field.click()
    except StaleElementReferenceException:
        field = typing.ordinary_text_field(driver, host)
        field.click()
    typing.select_first_input_keyboard(driver, typing.first_input.TINYPY)
    return field


def pid_at(simulator: Simulator, entry: dict, when: str) -> int | None:
    try:
        pid = simulator.keyboard_pid()
    except Exception as error:  # noqa: BLE001
        entry["errors"].append(error_line(f"pid {when}", error))
        pid = None
    entry["pids"][when] = pid
    return pid


def sample_memory(
    simulator: Simulator, artifacts: Path, entry: dict, stage: str
) -> None:
    from tinypy.simulator import memory_sample

    phase = f"gloss-load-{entry['table']}-{stage}"
    try:
        with time_limit(35, phase):
            sample = memory_sample(lambda: simulator.memory(artifacts, phase), phase)
    except RecordDeadline as error:
        if str(error) != phase:
            raise
        sample = {"error": "35-second memory sampler limit"}
    if "error" in sample:
        entry["errors"].append(error_line(stage, RuntimeError(sample["error"])))
    entry["memory"][stage] = sample


def probe_candidate(driver: WebDriver, probe: Probe, *, expand: bool) -> dict:
    from tinypy import test_typing as typing

    item = typing.labelled_candidate(driver, probe.word)
    if item is None and expand:
        toggles = typing.by_id(driver, typing.EXPAND)
        if toggles:
            typing.tap(toggles[0])
            item = typing.labelled_candidate(driver, probe.word)
    actual = (item.get_attribute("value") or "") if item is not None else None
    return {
        "word": probe.word,
        "pinyin": probe.pinyin,
        "expected_gloss": probe.gloss,
        "should_show": probe.should_show,
        "candidate_visible": item is not None,
        "shown_gloss": actual,
        "matches": (actual == probe.gloss) == probe.should_show
        if item is not None
        else None,
    }


def populated_lookups(
    driver: WebDriver,
    simulator: Simulator,
    artifacts: Path,
    fixture: Fixture,
    entry: dict,
    centers: dict[str, tuple[int, int]],
    tapped_at: float,
) -> None:
    from tinypy import test_typing as typing

    first, *others = fixture.probes
    deadline = tapped_at + LOOKUP_SECONDS
    reload = entry["reload"]
    pid_at(simulator, entry, "before_first_lookup")
    # Allow one observation even if the stock host took the whole window to
    # refocus. Mark it late so it gives no evidence of a fast reload.
    while True:
        enter_pinyin(driver, first.pinyin, centers)
        observation = probe_candidate(driver, first, expand=False)
        observed = time.monotonic()
        observed_wall_ns = time.time_ns()
        observation["seconds_after_import_tap"] = round(observed - tapped_at, 3)
        entry["lookups"].append(observation)
        if len(entry["lookups"]) == 1:
            pid = pid_at(simulator, entry, "first_lookup")
            before = entry["pids"]["before_import"]
            reload["pid_changed_between_import_and_first_lookup"] = (
                pid != before if pid is not None and before is not None else None
            )
        if observation["matches"]:
            written_ns = entry.get("stored", {}).get("write_mtime_ns")
            reload.update(
                seconds_to_first_new_gloss=observation["seconds_after_import_tap"],
                first_new_gloss_within_15_seconds=observed <= deadline,
                seconds_after_shared_file_write=round(
                    (observed_wall_ns - written_ns) / 1e9, 3
                )
                if written_ns is not None and observed_wall_ns >= written_ns
                else None,
            )
            pid_at(simulator, entry, "first_new_gloss")
            sample_memory(simulator, artifacts, entry, "first_new_gloss")
        # Selecting the first candidate ends the composition without deleting
        # anything from the Messages draft or the note.
        typing.tap(typing.first_candidate(driver))
        if observation["matches"] or time.monotonic() >= deadline:
            break

    for probe in others:
        enter_pinyin(driver, probe.pinyin, centers)
        entry["lookups"].append(probe_candidate(driver, probe, expand=True))
        typing.tap(typing.first_candidate(driver))


def populated_workload(
    driver: WebDriver, centers: dict[str, tuple[int, int]], progress: dict
) -> None:
    from tinypy import test_typing as typing

    while progress["committed_han"] < WORKLOAD_HAN:
        pinyin = typing.WORKLOAD[progress["commits"] % len(typing.WORKLOAD)]
        enter_pinyin(driver, pinyin, centers)
        first = typing.first_candidate(driver)
        label = first.get_attribute("label") or ""
        added = len(typing.HAN.findall(label))
        if not added:
            raise RuntimeError(
                f"Expected a Chinese first candidate for {pinyin}, got {label!r}"
            )
        typing.tap(first)
        progress["commits"] += 1
        progress["committed_han"] += added


def import_fixture(
    driver: WebDriver,
    simulator: Simulator,
    files: GlossInbox,
    group_table: Path,
    fixture: Fixture,
    entry: dict,
) -> float:
    from tinypy import test_typing as typing

    home_screen(driver, simulator)
    entry["full_access"] = home_access_state(
        driver, simulator, True, evidence_prefix=f"gloss-load-{fixture.name}-access"
    )
    actual_before = file_data(group_table)
    expected = expected_receipt(fixture.data, actual_before or b"")
    entry["expected_for_actual_start"] = expected.record()
    files.inbox.write_bytes(fixture.data)
    open_user_gloss(driver)

    if not typing.element(driver, GLOSS_IMPORT_FILE_ID).is_enabled():
        raise RuntimeError(
            "Import disabled in 自定义释义 with the current Full Access state"
        )
    row = typing.element(driver, GLOSS_IMPORT_INBOX_ID)
    entry["inbox_label"] = row.get_attribute("label")
    if not row.is_enabled():
        raise RuntimeError("The inbox's 导入 button is disabled")
    pid_at(simulator, entry, "before_import")
    tapped_at = time.monotonic()
    try:
        entry["shown_receipt"] = tap_import_inbox(driver, row, include_errors=True)
    except Exception as error:  # noqa: BLE001
        entry["errors"].append(error_line("read import receipt", error))
    finally:
        entry["seconds_to_receipt"] = round(time.monotonic() - tapped_at, 3)
        pid_at(simulator, entry, "after_import")
        post = file_data(group_table)
        expected_post = expected.merged if expected.accepted else actual_before
        entry["stored"] = {
            **file_evidence(post),
            "matches_expected_bytes": post == expected_post,
            "unchanged": post == actual_before,
            "write_mtime_ns": group_table.stat().st_mtime_ns
            if post is not None and post != actual_before
            else None,
        }
        entry["receipt_matches"] = (
            entry["shown_receipt"] == entry["expected_receipt"]["label"]
        )
        entry["receipt_matches_actual_start"] = entry["shown_receipt"] == expected.label
        inbox_now = file_data(files.inbox)
        archive_now = file_data(files.archive)
        entry["inbox_renamed"] = inbox_now is None and archive_now == fixture.data
        entry["inbox_retained"] = inbox_now == fixture.data
    return tapped_at


def restore_files(
    originals: dict[str, tuple[Path, bytes | None]], record: dict
) -> None:
    for role, (path, original) in originals.items():
        try:
            if original is None:
                path.unlink(missing_ok=True)
            elif file_data(path) != original:
                path.write_bytes(original)
            if file_data(path) != original:
                raise OSError("read-back differs from the pre-import state")
            record["files_restored"].append(role)
        except Exception as error:  # noqa: BLE001
            record["errors"].append(error_line(f"restore {role}", error))
    record["cleanup"] = (
        "restored" if len(record["files_restored"]) == len(originals) else "incomplete"
    )


def measure(
    driver: WebDriver,
    simulator: Simulator,
    artifacts: Path,
    host: str,
    field: WebElement,
) -> None:
    """Record-only probe; it owns only the four originally empty gloss paths."""
    import pytest

    from tinypy import retries
    from tinypy import test_typing as typing
    from tinypy.simulator import read_plist
    from tinypy.test_migration_faults import group_rime, private_rime

    started = time.monotonic()
    record = {
        "started_at": datetime.now(UTC).isoformat(),
        "host": host,
        "simulator_udid": simulator.udid,
        "runtime": simulator.runtime,
        "full_access": {"confirmed": False},
        "budget_bytes": typing.FOOTPRINT_BUDGET,
        "planned_hanzi_per_table": WORKLOAD_HAN,
        "pid_sampling": "The harness does not restart the keyboard during this record",
        "lookup_window_seconds_after_import_tap": LOOKUP_SECONDS,
        "time_budget_seconds": LOAD_SECONDS,
        "tables": [],
        "errors": [],
        "cleanup": "unnecessary",
        "files_restored": [],
    }
    originals: dict[str, tuple[Path, bytes | None]] = {}
    diagnostic_errors = (Exception, pytest.fail.Exception, pytest.skip.Exception)
    stage = "prepare the generated tables"
    try:
        with time_limit(LOAD_SECONDS, "whole gloss-load record"):
            inputs = fixtures()
            prior = b""
            for fixture in inputs:
                expected = expected_receipt(fixture.data, prior)
                record["tables"].append(table_record(fixture, expected))
                if expected.accepted:
                    prior = expected.merged

            stage = "identify the simulator build"
            app = read_plist(simulator.extension_path.parents[2] / "Info.plist")
            record["app"] = {
                "bundle_id": simulator.bundle_id,
                "version": app.get("CFBundleShortVersionString"),
                "build": app.get("CFBundleVersion"),
            }
            source_info = artifacts.parent / "source.txt"
            if source_info.is_file():
                record["app"]["ci_source"] = dict(
                    line.split("=", 1)
                    for line in source_info.read_text(encoding="utf-8").splitlines()
                    if "=" in line
                )
            stage = "confirm Full Access for import with the current Settings state"
            home_screen(driver, simulator)
            record["full_access"] = {
                "confirmed": True,
                **home_access_state(
                    driver, simulator, True, evidence_prefix="gloss-load-preflight"
                ),
            }

            stage = "prepare the same stock text host and warm keyboard"
            field = focus_stock_host(driver, host, field)
            typing.calibrate_keyboard(driver, save_origin=False)
            letters = set("".join(typing.WORKLOAD))
            for probe in inputs[0].probes:
                letters.update(probe.pinyin)
            centers = {
                letter: typing.center(
                    typing.element(driver, f"{typing.KEY_PREFIX}{letter}")
                )
                for letter in sorted(letters)
            }

            stage = "find the empty table, private mirror and Files inbox"
            files = GlossInbox.at(simulator)
            group_table = group_rime(simulator) / FILENAME
            private_table = private_rime(simulator) / FILENAME
            paths = {
                "app_group": group_table,
                "keyboard_private": private_table,
                "files_inbox": files.inbox,
                "files_archive": files.archive,
            }
            snapshots = {}
            for role, path in paths.items():
                if path.is_symlink():
                    raise RuntimeError(f"Fresh simulator has a symlink at {path.name}")
                data = file_data(path)
                if data:
                    raise RuntimeError(
                        f"Fresh simulator already contains {role}/{path.name}"
                    )
                snapshots[role] = (path, data)
            originals = snapshots

            for fixture, entry in zip(inputs, record["tables"], strict=True):
                stage = f"{fixture.name} import"
                try:
                    tapped_at = import_fixture(
                        driver, simulator, files, group_table, fixture, entry
                    )
                except diagnostic_errors as error:
                    entry["errors"].append(error_line(stage, error))
                    continue
                if not fixture.probes:
                    continue

                stage = f"{fixture.name} lookups"
                entry["reload"] = {
                    "seconds_to_first_new_gloss": None,
                    "first_new_gloss_within_15_seconds": False,
                    "pid_changed_between_import_and_first_lookup": None,
                }
                try:
                    field = focus_stock_host(driver, host, field)
                    entry["reload"]["host_ready_seconds_after_import_tap"] = round(
                        time.monotonic() - tapped_at, 3
                    )
                    populated_lookups(
                        driver, simulator, artifacts, fixture, entry, centers, tapped_at
                    )
                except diagnostic_errors as error:
                    entry["errors"].append(error_line(stage, error))
                    # Some lookups can fail before the keyboard is ready to type.
                    if not entry["lookups"]:
                        continue

                stage = f"{fixture.name} workload"
                progress = entry["workload"] = {"committed_han": 0, "commits": 0}
                try:
                    with time_limit(WORKLOAD_SECONDS, stage):
                        populated_workload(driver, centers, progress)
                except RecordDeadline as error:
                    if str(error) != stage:
                        raise
                    entry["errors"].append(error_line(stage, error))
                except diagnostic_errors as error:
                    entry["errors"].append(error_line(stage, error))
                phase = (
                    "after_workload"
                    if progress["committed_han"] >= WORKLOAD_HAN
                    else "after_partial_workload"
                )
                stage = f"{fixture.name} {phase} memory"
                try:
                    sample_memory(simulator, artifacts, entry, phase)
                except diagnostic_errors as error:
                    entry["errors"].append(error_line(stage, error))
    except (*diagnostic_errors, RecordDeadline) as error:
        record["errors"].append(error_line(stage, error))
    finally:
        if originals:
            restore_files(originals, record)
        record["finished_at"] = datetime.now(UTC).isoformat()
        record["elapsed_seconds"] = round(time.monotonic() - started, 2)
        try:
            (artifacts / "user-gloss-load.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except Exception as error:  # noqa: BLE001
            record["errors"].append(error_line("save user-gloss-load.json", error))
        matching = sum(entry["receipt_matches"] is True for entry in record["tables"])
        footprints = []
        for entry in record["tables"]:
            if entry["table"] == "over":
                continue
            first = (
                entry["memory"]
                .get("first_new_gloss", {})
                .get("physical_footprint_mib", "—")
            )
            end = (
                entry["memory"]
                .get("after_workload", {})
                .get("physical_footprint_mib", "—")
            )
            footprints.append(f"{entry['table']} {first}/{end} MiB")
        errors = record["errors"] + [
            line for entry in record["tables"] for line in entry["errors"]
        ]
        suffix = f", {len(errors)} errors, first {errors[0]}" if errors else ""
        retries.announce(
            f"USER GLOSS LOAD {matching}/3 receipts matched, {' '.join(footprints)}, cleanup {record['cleanup']}, "
            f"{record['elapsed_seconds']} s{suffix}"
        )
