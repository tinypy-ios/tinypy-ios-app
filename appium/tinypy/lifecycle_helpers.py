import re
from collections.abc import Iterable, Sequence

# Accept both the pre-round-13 wording ("文件超出上限，本次保留 N 条…") and the
# round-13 wording that counts capacity omissions separately ("…；超出上限没导入 K 条").
GLOSS_IMPORT_RESULT_RE = re.compile(
    r"^(?:文件超出上限，本次)?(?P<verb>导入|保留) (?P<imported>\d[\d,]*) 条"
    r"(?:，(?:其中)?替换 (?P<replaced>\d[\d,]*) 条)?"
    r"(?:，跳过 (?P<skipped>\d[\d,]*) 行(?:（空行、注释或格式不对）)?)?"
    r"(?:[，；]超出上限没导入 (?P<over_limit>\d[\d,]*) [条行])?"
    r"(?:[，；](?P<tail>文件太长，后面没读完))?"
    r"。?$"
)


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


def candidate_gloss(snapshot: Sequence[dict[str, str]], target: str) -> str | None:
    """Return the gloss under the first visible candidate labelled `target`."""
    return next((item["comment"] for item in snapshot if item["label"] == target), None)


def parse_gloss_import_result(label: str | None) -> dict[str, int | bool] | None:
    """Parse TinyPY's gloss-import outcome text across both old and new wordings."""
    match = GLOSS_IMPORT_RESULT_RE.match((label or "").strip())
    if match is None:
        return None
    over_limit_raw = match.group("over_limit")
    over_limit = (
        int(over_limit_raw.replace(",", "")) if over_limit_raw is not None else 0
    )
    input_truncated = match.group("tail") is not None
    return {
        "imported": int(match.group("imported").replace(",", "")),
        "replaced": int((match.group("replaced") or "0").replace(",", "")),
        "skipped": int((match.group("skipped") or "0").replace(",", "")),
        "over_limit": over_limit,
        "limited": match.group("verb") == "保留" or over_limit > 0 or input_truncated,
        "input_truncated": input_truncated,
    }
