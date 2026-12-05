import codecs

from tinypy.user_gloss_load import (
    LARGE_BYTES,
    LIMIT_MESSAGE,
    MAX_BYTES,
    expected_receipt,
    fixtures,
    read_rows,
)


def test_gloss_fixtures_exercise_parse_and_merge_limits() -> None:
    small, large, over = fixtures()
    assert [fixture.name for fixture in (small, large, over)] == [
        "small",
        "large",
        "over",
    ]
    assert small.data.startswith(codecs.BOM_UTF8)
    physical = small.data.removeprefix(codecs.BOM_UTF8).split(b"\r\n")[:-1]
    assert len(physical) == 3000
    assert sum(line.startswith(b"#") for line in physical) == 5
    assert physical.count(b"") == 5
    assert sum(b"GBK row" in line for line in physical) == 2
    valid = [line for line in physical if len(read_rows(line)[0]) == 1]
    assert len(valid) == 2985
    assert sum(line.startswith(b"en\t") for line in valid) == 995

    receipt = expected_receipt(small.data)
    assert receipt.label == "导入 2965 条，替换 0 条，跳过 15 行"
    cleaned, skipped, _ = read_rows(receipt.merged)
    assert skipped == 0
    assert sum(row.reading != "*" for row in cleaned) == 10
    assert len(valid) - len(cleaned) == 20
    assert all(8 <= len(row.gloss) <= 40 for row in cleaned)
    assert all(row.word != row.word.lower() for row in cleaned if row.english)
    assert len({row.gloss for row in cleaned if row.english}) == 995
    by_key = {(row.word, row.reading): row.gloss for row in cleaned}
    assert by_key["苹果", "*"] == "small orchard apple"
    assert by_key["一行", "yi_hang"] == "small one row"
    assert ("一行", "yi_xing") not in by_key
    assert ("一行", "*") not in by_key

    assert len(large.data.splitlines()) == 20_000
    assert len(large.data) == LARGE_BYTES
    replacement = expected_receipt(large.data, receipt.merged)
    assert replacement.label == "导入 20000 条，替换 2965 条，跳过 0 行"
    assert replacement.merged_entries == 20_000
    assert len(replacement.merged) < MAX_BYTES
    assert all(8 <= len(row.gloss) <= 40 for row in read_rows(large.data)[0])
    assert len(over.data.splitlines()) == 20_001
    assert len(over.data) < MAX_BYTES
    rejected = expected_receipt(over.data, replacement.merged)
    assert rejected.label == LIMIT_MESSAGE
    assert not rejected.accepted
    assert rejected.merged_entries == 20_001
    assert len(rejected.merged) < MAX_BYTES


def test_receipt_counts_existing_keys_and_keeps_last_incoming_variant() -> None:
    stored = (
        "# retain this comment\n再见\t*\tsee you\n一行\tyi_hang\told row\n".encode()
    )
    incoming = (
        codecs.BOM_UTF8
        + "一行\t YI  HANG \tfirst\r\n# ignore\r\n\r\n".encode()
        + "en\tWord\t大写\r\nen\tword\t小写\r\n一行\tyi_hang\tlast\r\n".encode()
        + b"bad\tcolumns\r\n\xff\r\n"
    )
    result = expected_receipt(incoming, stored)
    assert result.label == "导入 3 条，替换 1 条，跳过 4 行"
    assert (
        result.merged
        == (
            "# retain this comment\n再见\t*\tsee you\nen\tWord\t大写\n"
            "en\tword\t小写\n一行\tyi_hang\tlast\n"
        ).encode()
    )


def test_receipt_byte_limit_applies_to_the_normalized_merged_table() -> None:
    at_limit = b"token\t*\t" + b"x" * (MAX_BYTES - 9) + b"\r\n"
    accepted = expected_receipt(at_limit)
    assert len(accepted.merged) == MAX_BYTES
    assert accepted.accepted
    assert len(at_limit) > MAX_BYTES
    rejected = expected_receipt(b"another\t*\tentry\n", accepted.merged)
    assert rejected.merged_entries == 2
    assert rejected.label == LIMIT_MESSAGE
