"""Scrape restaurant websites for menu items (offline spike).

Run on your Mac (not on the server):

    # put GEMINI_API_KEY=... in .env (free key from aistudio.google.com)
    python manage.py scrape_menus --limit 5 --dry-run
    python manage.py scrape_menus --limit 20
    python manage.py scrape_menus --place-id ChIJ... --refresh

Restaurants come from the Google-backed pool (community.Restaurant). MenuStat
chains are skipped. Only places with a non-empty PlaceEnrichment.website_uri
are attempted. Results land in community.MenuScrape for evaluation; the live
Menu box / ranking are unchanged in this spike.
"""

import time

from django.conf import settings
from django.core.management.base import BaseCommand

from community.keys import GOOGLE
from community.models import MenuScrape, PlaceEnrichment, Restaurant
from search import menu_estimate, menu_scrape
from search.menustat import match_menustat_restaurant


class Command(BaseCommand):
    help = "Scrape restaurant websites for menus with Gemini (run locally)."
    stealth_options = ("generate", "fetch")  # tests inject fakes

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit", type=int, default=0, help="Stop after N (0 = all)."
        )
        parser.add_argument(
            "--sleep", type=float, default=2.0, help="Seconds between restaurants."
        )
        parser.add_argument(
            "--refresh", action="store_true", help="Redo saved scrapes."
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Print only; save nothing."
        )
        parser.add_argument(
            "--place-id",
            default="",
            help="Scrape only this Google place_id.",
        )
        parser.add_argument(
            "--model", default="", help="Gemini model (default: settings)."
        )

    def handle(self, *args, **options):
        model = options["model"] or settings.GEMINI_MODEL
        place_id = (options["place_id"] or "").strip()

        rows = list(
            Restaurant.pool.filter(business_status__in=(Restaurant.OPERATIONAL, ""))
            .order_by("place_id")
            .values("place_id", "name")
        )
        if place_id:
            rows = [r for r in rows if r["place_id"] == place_id]

        websites = {
            e["place_id"]: (e["website_uri"] or "").strip()
            for e in PlaceEnrichment.objects.filter(
                kind=GOOGLE, place_id__in=[r["place_id"] for r in rows]
            ).values("place_id", "website_uri")
            if (e["website_uri"] or "").strip()
        }

        menustat = [r for r in rows if match_menustat_restaurant(r["name"])]
        todo = [
            r
            for r in rows
            if not match_menustat_restaurant(r["name"]) and r["place_id"] in websites
        ]
        if not options["refresh"]:
            done = {
                pid
                for pid, tag in MenuScrape.objects.values_list("place_id", "model_name")
                if menu_scrape.is_current(tag)
            }
            todo = [r for r in todo if r["place_id"] not in done]
        if options["limit"]:
            todo = todo[: options["limit"]]

        self.stdout.write(
            f"{len(rows)} restaurants, {len(menustat)} MenuStat, "
            f"{len(websites)} with website; {len(todo)} to scrape."
        )
        if not todo:
            return

        generate = options.get("generate") or menu_estimate.gemini_generate(model)
        fetch = options.get("fetch") or menu_scrape.default_fetch

        ok = failed = 0
        for i, row in enumerate(todo):
            website = websites[row["place_id"]]
            try:
                result = menu_scrape.scrape_restaurant(
                    row["name"], website, generate=generate, fetch=fetch
                )
            except menu_estimate.RateLimited as exc:
                self.stderr.write(self.style.ERROR(f"Rate limited: {exc}"))
                break
            except Exception as exc:
                self.stderr.write(
                    self.style.ERROR(f"{row['place_id']} {row['name']}: {exc}")
                )
                failed += 1
                continue

            label = (
                f"{row['place_id']} {row['name']}: {result.status} "
                f"({len(result.items)} items)"
            )
            if result.notes:
                label += f" — {result.notes[:120]}"
            self.stdout.write(label)

            if result.status == "ok":
                ok += 1
            else:
                failed += 1

            if not options["dry_run"]:
                menu_scrape.save_result(row["place_id"], result, model_name=model)

            if options["sleep"] and i + 1 < len(todo):
                time.sleep(options["sleep"])

        self.stdout.write(f"Done. ok={ok} other={failed} dry_run={options['dry_run']}")
