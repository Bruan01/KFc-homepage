# pyright: reportMissingImports=false
"""Crawl external project and model rankings; run daily via cron."""
from django.core.management.base import BaseCommand, CommandError

from ...arena_leaderboards import ARENA_BOARDS, ARENA_SOURCE
from ...models import ModelLeaderboardSnapshot
from ...services import CRAWLERS, run_crawl


class Command(BaseCommand):
    help = "Crawl external project and model rankings (开源榜, LLM Stats and Arena)"

    def add_arguments(self, parser):
        parser.add_argument(
            "--source",
            choices=tuple(CRAWLERS),
            default=None,
            help="only crawl this source (default: all)",
        )
        parser.add_argument(
            "--if-missing", action="store_true",
            help="with --source arena, sync only if at least one board has never been populated",
        )

    def handle(self, *args, **options):
        source = options.get("source")
        if options["if_missing"]:
            if source != ARENA_SOURCE:
                raise CommandError("--if-missing requires --source arena")
            snapshots = ModelLeaderboardSnapshot.objects.filter(crawl_run__source=ARENA_SOURCE)
            if all(snapshots.filter(**{f"boards__{board}__isnull": False}).exists() for board in ARENA_BOARDS):
                self.stdout.write("arena: all boards already populated")
                return
        results = run_crawl([source] if source else None)
        for name, result in results.items():
            style = self.style.SUCCESS if result["status"] == "success" else self.style.WARNING
            self.stdout.write(style(f"{name}: {result['status']} ({result.get('count', 0)} items) {result.get('message', '')}"))
