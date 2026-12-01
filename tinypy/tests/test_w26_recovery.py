from pathlib import Path

import pytest

from test_w26_merge import TOOL_DIR, tsv

from rime_blacklist_merge import (
    events_data,
    latest_events,
    merge_blacklists,
    parse_events,
)

ROOT = TOOL_DIR.parent
STORE = "deleted_phrases.tsv"
LOG = ".tinypy-blacklist-events.tsv"
WORD = "苹果"
READING = "pingguo"


class Keyboard:
    def __init__(self, root: Path, *, upstream: bool = False) -> None:
        lua_lib = pytest.importorskip("lupa.lua54")
        self.root = root
        root.mkdir(exist_ok=True)
        lua = lua_lib.LuaRuntime(unpack_returned_tuples=True)
        lua.globals().root = root.as_posix()
        lua.execute("rime_api = {get_user_data_dir=function() return root end}")
        lua.execute("os.time = function() return 100 end")
        self.store = lua.execute(
            (ROOT / "rime-config/lua/phrase_blacklist_store.lua").read_text(
                encoding="utf-8"
            )
        )
        lua.globals().store = self.store
        lua.execute("package.loaded.phrase_blacklist_store = store")
        self.store.load()
        processor_root = ROOT / ("rime-config/lua" if upstream else "lua")
        source = (processor_root / "phrase_blacklist_processor.lua").read_text(
            encoding="utf-8"
        )
        lua.globals().processor = lua.execute(
            source.replace("return M\n", "M.record = record_recovery; return M\n")
        )
        lua.execute("package.loaded.phrase_blacklist_processor = processor")
        self.lua = lua
        self.processor = lua.globals().processor

    def delete(self, code: str) -> None:
        assert self.store.add(code, WORD)
        if self.processor.append_migration_event:
            self.processor.append_migration_event("D", code, WORD, 0)

    def spell(self, reading: str = READING) -> tuple[int, int]:
        syllables = self.lua.table_from(
            ["ping", "guo"] if reading == READING else ["p", "g"]
        )
        record = self.processor.record or self.store.record_commit_recovery
        return record(WORD, syllables, reading, 2)

    def hidden(self, code: str) -> bool:
        return self.store.is_deleted(code, WORD)

    def rows(self) -> bytes | None:
        file = self.root / STORE
        return file.read_bytes() if file.exists() else None

    def log(self):
        file = self.root / LOG
        return parse_events(file.read_bytes()) if file.exists() else []


def migrate(group: Keyboard, private: Keyboard, destination: Keyboard) -> Keyboard:
    events = group.log() + private.log()
    rows = merge_blacklists(group.rows(), private.rows(), tsv(), events)
    (destination.root / STORE).write_bytes(rows)
    (destination.root / LOG).write_bytes(events_data(latest_events(events)))
    return Keyboard(destination.root)


@pytest.mark.parametrize("direction", ["off-on", "on-off"])
@pytest.mark.parametrize(
    ("deleted", "spelled"), [(READING, READING), ("pg", READING), ("pg", "pg")]
)
def test_switch_between_spellings(tmp_path, direction, deleted, spelled):
    private, group = Keyboard(tmp_path / "private"), Keyboard(tmp_path / "group")
    source, destination = (
        (private, group) if direction == "off-on" else (group, private)
    )
    source.delete(deleted)
    assert source.spell(spelled) == (1, 0)
    assert source.hidden(deleted)
    decision = source.log()[0].decision
    assert decision is not None and source.log()[0].hits == 1

    active = migrate(group, private, destination)
    assert active.rows() == tsv(f"{deleted}\t{WORD}\t1")
    assert active.spell(spelled) == (1, 1)
    assert not active.hidden(deleted)
    (restored,) = active.log()
    assert (restored.operation, restored.hits, restored.decision) == ("R", 2, decision)


@pytest.mark.parametrize("upstream", [False, True])
@pytest.mark.parametrize("deleted", [READING, "pg"])
def test_restart_without_switch_matches_upstream(tmp_path, upstream, deleted):
    initial = Keyboard(tmp_path, upstream=upstream)
    initial.delete(deleted)
    assert initial.spell() == (1, 0)
    assert initial.rows() == tsv(f"{deleted}\t{WORD}\t1")
    restarted = Keyboard(tmp_path, upstream=upstream)
    assert restarted.spell() == (1, 1)
    assert not restarted.hidden(deleted)


@pytest.mark.parametrize("recover_first", [False, True])
def test_explicit_redelete_same_second_resets_after_switch(tmp_path, recover_first):
    private, group = Keyboard(tmp_path / "private"), Keyboard(tmp_path / "group")
    group.delete(READING)
    assert group.spell() == (1, 0)
    active = migrate(group, private, private)
    if recover_first:
        assert active.spell() == (1, 1)
        group = migrate(group, active, group)
    (previous,) = active.log()
    active.delete(READING)
    (redelete,) = active.log()
    assert redelete.timestamp == previous.timestamp
    assert redelete.decision > previous.decision
    assert redelete.hits == 0

    destination = migrate(group, active, group)
    assert destination.spell() == (1, 0)
    assert destination.hidden(READING)
    assert destination.spell() == (1, 1)
    assert not destination.hidden(READING)


def test_home_screen_restore_retains_decision(tmp_path):
    keyboard = Keyboard(tmp_path)
    keyboard.delete(READING)
    assert keyboard.spell() == (1, 0)
    (previous,) = keyboard.log()
    request = tmp_path / "deleted_phrases.restore"
    request.write_text(f"{READING}\t{WORD}\n", encoding="utf-8")
    source = (ROOT / "lua/english_hints.lua").read_text(encoding="utf-8")
    source = source.replace(
        "return M\n", "M.restore = apply_restore_requests; return M\n"
    )
    keyboard.lua.execute(source).restore()
    (restored,) = keyboard.log()
    assert restored.operation == "R" and restored.decision == previous.decision
    assert not keyboard.hidden(READING)
