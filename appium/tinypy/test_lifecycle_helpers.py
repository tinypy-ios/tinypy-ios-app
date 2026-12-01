from tinypy.lifecycle_helpers import candidate_index, candidate_snapshot


def test_candidate_index_returns_visible_position():
    assert candidate_index(["苹果", "🍎", "平果"], "平果") == 2


def test_candidate_index_reports_missing_candidate():
    assert candidate_index(["苹果", "🍎"], "平果") == -1


def test_candidate_snapshot_normalizes_missing_accessibility_values():
    assert candidate_snapshot([("苹果", "n. apple"), (None, None)]) == [
        {"label": "苹果", "comment": "n. apple"},
        {"label": "", "comment": ""},
    ]
