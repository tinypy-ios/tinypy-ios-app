from tinypy.lifecycle_helpers import candidate_index


def test_candidate_index_returns_visible_position():
    assert candidate_index(["苹果", "🍎", "平果"], "平果") == 2


def test_candidate_index_reports_missing_candidate():
    assert candidate_index(["苹果", "🍎"], "平果") == -1
