"""Arena's CC BY 4.0 leaderboard snapshots from the Hugging Face Dataset Viewer."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
import math
from urllib.error import URLError
from urllib.parse import urlencode

ARENA_SOURCE = "arena"
DATASET = "lmarena-ai/leaderboard-dataset"
DATASET_URL = f"https://huggingface.co/datasets/{DATASET}"
ROWS_URL = "https://datasets-server.huggingface.co/rows"
PAGE_SIZE = 100

# board: (dataset subset, category, official leaderboard path)
ARENA_BOARDS = {
    "agent": ("agent_capability", "overall", "agent"),
    "text": ("text_style_control", "overall", "text"),
    "vision": ("vision_style_control", "overall", "vision"),
    "search": ("search", "overall", "search"),
    "document": ("document", "overall", "document"),
    "webdev": ("webdev", "overall", "code/webdev"),
    "image-to-webdev": ("webdev", "image_to_webdev", "code/image-to-webdev"),
    "text-to-image": ("text_to_image", "overall", "text-to-image"),
    "image-edit": ("image_edit", "overall", "image-edit"),
    "text-to-video": ("text_to_video", "overall", "text-to-video"),
    "image-to-video": ("image_to_video", "overall", "image-to-video"),
    "video-edit": ("video_edit", "overall", "video-edit"),
}


def _get_rows(config, category, fetch_text):
    """Read the requested category from the category-grouped latest split."""
    rows = []
    total = None
    offset = 0
    while total is None or offset < total:
        query = urlencode({
            "dataset": DATASET, "config": config, "split": "latest",
            "offset": offset, "length": PAGE_SIZE,
        })
        payload = json.loads(fetch_text(f"{ROWS_URL}?{query}"))
        page = payload["rows"]
        row_count = payload["num_rows_total"]
        if total is None:
            total = row_count
        if total != row_count or payload.get("partial") or len(page) != min(PAGE_SIZE, total - offset):
            raise ValueError("Arena dataset changed or returned an incomplete page")
        for entry in page:
            row = entry["row"]
            if row["category"] == category:
                rows.append(row)
            elif rows:
                return rows
        offset += len(page)
    return rows


def read_board(board, fetch_text):
    config, category, _ = ARENA_BOARDS[board]
    rows = _get_rows(config, category, fetch_text)
    if not rows:
        raise ValueError("Arena category has no rows")
    agent = board == "agent"
    score_key = "index_score" if agent else "rating"
    lower_key = "index_score_ci_lower" if agent else "rating_lower"
    upper_key = "index_score_ci_upper" if agent else "rating_upper"
    count_key = "session_count" if agent else "vote_count"
    dates = {date.fromisoformat(row["leaderboard_publish_date"]) for row in rows}
    if len(dates) != 1:
        raise ValueError("Arena category contains more than one publication date")

    items = []
    for row in rows:
        name = row["model_name"].strip()
        rank, score, count = row["rank"], row[score_key], row[count_key]
        lower, upper = row[lower_key], row[upper_key]
        if (
            not name or type(rank) is not int or rank < 1
            or not math.isfinite(score) or type(count) not in (int, float) or count < 0 or count % 1 != 0
            or not all(bound is None or math.isfinite(bound) for bound in (lower, upper))
        ):
            raise ValueError("Arena category contains an invalid ranked model")
        items.append({
            "rank": rank, "name": name, "organization": (row["organization"] or "").strip(),
            "license": (row["license"] or "").strip(), "score": score,
            "lower": lower, "upper": upper, "count": int(count),
        })
    items.sort(key=lambda item: item["rank"])
    if items[0]["rank"] != 1 or len({(item["rank"], item["name"]) for item in items}) != len(items):
        raise ValueError("Arena category is missing rank one or contains duplicate ranked rows")
    return {"items": items, "published_at": dates.pop().isoformat()}


def fetch_boards(fetch_text):
    boards, errors = {}, {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        pending = {board: pool.submit(read_board, board, fetch_text) for board in ARENA_BOARDS}
        for board, future in pending.items():
            try:
                boards[board] = future.result()
            except (ValueError, TypeError, KeyError, AttributeError, URLError, OSError) as exc:
                errors[board] = f"{type(exc).__name__}: {exc}"
    return boards, errors
