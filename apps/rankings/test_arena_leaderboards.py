from io import StringIO
import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from .arena_leaderboards import ARENA_BOARDS, ARENA_SOURCE, read_board
from .model_leaderboards import LLM_STATS_SOURCE
from .models import CrawlRun, ModelLeaderboardSnapshot
from .services import run_crawl


class ArenaDatasetTests(SimpleTestCase):
    def test_reads_only_selected_category_across_pages(self):
        base = {
            "model_name": "Code Model", "organization": "Lab", "license": "MIT",
            "rating": 1400, "rating_lower": 1390, "rating_upper": 1410,
            "vote_count": 120.0, "rank": 1, "leaderboard_publish_date": "2026-12-02",
        }
        rows = [
            dict(base, category="overall"),
            dict(base, category="image_to_webdev"),
            dict(base, category="image_to_webdev", rank=2),
            dict(base, category="webdev"),
        ]
        offsets = []

        def fetch(url):
            params = parse_qs(urlsplit(url).query)
            offset = int(params["offset"][0])
            offsets.append(offset)
            self.assertEqual(params["config"], ["webdev"])
            self.assertEqual(params["split"], ["latest"])
            return json.dumps({
                "rows": [{"row": row} for row in rows[offset:offset + 2]],
                "num_rows_total": len(rows),
            })

        with patch("apps.rankings.arena_leaderboards.PAGE_SIZE", 2):
            board = read_board("image-to-webdev", fetch)
        self.assertEqual(offsets, [0, 2])
        self.assertEqual(board["published_at"], "2026-12-02")
        self.assertEqual([item["rank"] for item in board["items"]], [1, 2])
        self.assertIs(type(board["items"][0]["count"]), int)


class ArenaSnapshotTests(TestCase):
    def arena_data(self, board):
        response = self.client.get("/api/rankings/models/arena", {"board": board})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_partial_update_preserves_board_and_does_not_replace_llm_stats(self):
        original_run = CrawlRun.objects.create(source=LLM_STATS_SOURCE, status=CrawlRun.STATUS_SUCCESS)
        llm_stats_items = [{"name": "LLM Stats model"}]
        ModelLeaderboardSnapshot.objects.create(
            crawl_run=original_run, captured_at="2026-11-30",
            boards={"overall": llm_stats_items, "coding": []},
        )
        previous = {"items": [{"name": "WebDev previous model"}], "published_at": "2026-12-01"}
        current = {"items": [{"name": "Text current model"}], "published_at": "2026-12-02"}

        with patch("apps.rankings.services.fetch_arena_boards", return_value=({"webdev": previous}, {})):
            run_crawl([ARENA_SOURCE], analyze=False)
        with patch("apps.rankings.services.fetch_arena_boards", return_value=({"text": current}, {"webdev": "timeout"})):
            run_crawl([ARENA_SOURCE], analyze=False)

        self.assertEqual(self.arena_data("webdev")["items"], previous["items"])
        self.assertTrue(self.arena_data("webdev")["update_failed"])
        self.assertEqual(self.arena_data("text")["published_at"], current["published_at"])
        self.assertFalse(self.arena_data("text")["update_failed"])
        self.assertEqual(self.client.get("/api/rankings/models").json()["items"], llm_stats_items)
        self.assertEqual(self.client.get("/api/rankings/models/arena?board=alignment").status_code, 400)

    def test_bootstrap_skips_network_after_every_board_has_data(self):
        original_run = CrawlRun.objects.create(source=ARENA_SOURCE, status=CrawlRun.STATUS_SUCCESS)
        ModelLeaderboardSnapshot.objects.create(
            crawl_run=original_run, captured_at="2026-12-02",
            boards={board: {"items": [{"name": "Model"}]} for board in ARENA_BOARDS},
        )
        output = StringIO()
        with patch("apps.rankings.services.fetch_arena_boards") as fetch:
            call_command("crawl_external", source=ARENA_SOURCE, if_missing=True, stdout=output)
        fetch.assert_not_called()
        self.assertIn("all boards already populated", output.getvalue())
