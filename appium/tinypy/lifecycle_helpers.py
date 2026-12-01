from collections.abc import Sequence


def candidate_index(labels: Sequence[str], target: str) -> int:
    """Return the visible candidate index, or -1 when it is not visible."""
    try:
        return labels.index(target)
    except ValueError:
        return -1
