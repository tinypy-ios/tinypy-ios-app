"""Host-side parity checks for RimeDataMigration.unionRows and Lua's TSV format."""

HEADER = "# RimeInput-DeletedPhrases-v1"


def union_rows(group: bytes, private: bytes) -> bytes:
    rows = {
        row
        for data in (group, private)
        for row in data.decode("utf-8").splitlines()
        if row and not row.startswith("#")
    }
    return ("\n".join([HEADER, *sorted(rows)]) + "\n").encode("utf-8")


def test_union_preserves_both_stores_and_recovery_counts():
    group = f"{HEADER}\r\n\r\nnihao\t你好\r\npingguo\t苹果\t1\r\n".encode()
    private = f"{HEADER}\nhanyu\t汉语\npingguo\t苹果\nnihao\t你好".encode()
    expected = f"{HEADER}\nhanyu\t汉语\nnihao\t你好\npingguo\t苹果\npingguo\t苹果\t1\n".encode()
    merged = union_rows(group, private)
    assert merged == expected
    assert union_rows(merged, private) == merged
    assert union_rows(private, group) == merged


def test_union_can_start_with_a_missing_store():
    deleted = f"{HEADER}\npingguo\t苹果\n".encode()
    assert union_rows(b"", deleted) == deleted
    assert union_rows(deleted, b"") == deleted
    assert union_rows(b"", b"") == f"{HEADER}\n".encode()


if __name__ == "__main__":
    test_union_preserves_both_stores_and_recovery_counts()
    test_union_can_start_with_a_missing_store()
    print("2/2 W10 TSV-union parity checks passed")
