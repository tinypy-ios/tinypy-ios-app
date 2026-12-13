from tinypy.lifecycle_helpers import (
    candidate_index,
    candidate_snapshot,
    parse_gloss_import_result,
)


def test_candidate_index_returns_visible_position():
    assert candidate_index(["苹果", "🍎", "平果"], "平果") == 2


def test_candidate_index_reports_missing_candidate():
    assert candidate_index(["苹果", "🍎"], "平果") == -1


def test_candidate_snapshot_normalizes_missing_accessibility_values():
    assert candidate_snapshot([("苹果", "n. apple"), (None, None)]) == [
        {"label": "苹果", "comment": "n. apple"},
        {"label": "", "comment": ""},
    ]


def test_parse_gloss_import_result_accepts_old_and_new_wordings():
    assert parse_gloss_import_result("导入 3 条，替换 0 条，跳过 0 行") == {
        "imported": 3,
        "replaced": 0,
        "skipped": 0,
        "over_limit": 0,
        "limited": False,
        "input_truncated": False,
    }
    assert parse_gloss_import_result(
        "文件超出上限，本次保留 20000 条，替换 0 条，跳过 1 行。"
    ) == {
        "imported": 20000,
        "replaced": 0,
        "skipped": 1,
        "over_limit": 0,
        "limited": True,
        "input_truncated": False,
    }
    assert parse_gloss_import_result("导入 20,000 条，替换 5,000 条，跳过 0 行") == {
        "imported": 20000,
        "replaced": 5000,
        "skipped": 0,
        "over_limit": 0,
        "limited": False,
        "input_truncated": False,
    }
    assert parse_gloss_import_result(
        "导入 20,000 条，替换 0 条，跳过 0 行；超出上限没导入 1 条"
    ) == {
        "imported": 20000,
        "replaced": 0,
        "skipped": 0,
        "over_limit": 1,
        "limited": True,
        "input_truncated": False,
    }
    assert parse_gloss_import_result(
        "导入 20,000 条，替换 0 条，跳过 2 行；超出上限没导入 15 条；文件太长，后面没读完"
    ) == {
        "imported": 20000,
        "replaced": 0,
        "skipped": 2,
        "over_limit": 15,
        "limited": True,
        "input_truncated": True,
    }
    assert parse_gloss_import_result("读不到导入文件，稍后再试") is None
    assert parse_gloss_import_result(None) is None


def test_parse_gloss_import_result_reads_the_short_wording() -> None:
    """Wave 15 drops zero clauses and explains skipped rows."""
    assert parse_gloss_import_result("导入 3 条") == {
        "imported": 3,
        "replaced": 0,
        "skipped": 0,
        "over_limit": 0,
        "limited": False,
        "input_truncated": False,
    }
    assert parse_gloss_import_result(
        "导入 3 条，其中替换 1 条，跳过 2 行（空行、注释或格式不对）；"
        "超出上限没导入 4 条；文件太长，后面没读完"
    ) == {
        "imported": 3,
        "replaced": 1,
        "skipped": 2,
        "over_limit": 4,
        "limited": True,
        "input_truncated": True,
    }
    assert (
        parse_gloss_import_result("导入 0 条；超出上限没导入 1 条")["over_limit"] == 1
    )
