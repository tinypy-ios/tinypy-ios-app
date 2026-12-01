from collections.abc import Iterable, Sequence


def candidate_index(labels: Sequence[str], target: str) -> int:
    """Return the visible candidate index, or -1 when it is not visible."""
    try:
        return labels.index(target)
    except ValueError:
        return -1


def candidate_snapshot(
    items: Iterable[tuple[str | None, str | None]],
) -> list[dict[str, str]]:
    return [
        {"label": label or "", "comment": comment or ""} for label, comment in items
    ]
