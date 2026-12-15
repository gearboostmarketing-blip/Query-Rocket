from django.core.management.base import BaseCommand

from data import metrics


class Command(BaseCommand):
    help = "Recompute Data Rocket's daily numbers for every client (e.g. --days 90 to backfill)."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=35)

    def handle(self, *args, **opts):
        n = metrics.rollup_all(days=max(1, min(800, opts["days"])))
        self.stdout.write(f"Rolled up {n} numbers.")
