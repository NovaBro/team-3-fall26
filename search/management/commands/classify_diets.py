"""Label which diets each restaurant serves, with Gemini (run locally).

    # put GEMINI_API_KEY=... in .env (free key from aistudio.google.com)
    python manage.py classify_diets --limit 10 --dry-run   # look, save nothing
    python manage.py classify_diets                        # all missing ones
    python manage.py classify_diets --refresh              # redo saved ones

Evidence per restaurant: its saved Google reviews plus its menu (MenuStat for
chains, else the estimate from ``estimate_menus``). Several restaurants go in
one Gemini call (``--batch``); the command waits ``--sleep`` seconds between
calls and stops cleanly at the rate limit, so a re-run picks up where it
stopped.
"""

import time
from collections import Counter

from django.conf import settings
from django.core.management.base import BaseCommand

from community.models import DietLabel, Restaurant
from search import diet_classify


class Command(BaseCommand):
    help = "Label restaurant diets (yes/no) with Gemini from reviews and menus."
    stealth_options = ("generate",)  # tests pass a fake Gemini

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit", type=int, default=0, help="Stop after N (0 = all)."
        )
        parser.add_argument(
            "--batch", type=int, default=5, help="Restaurants per Gemini call."
        )
        parser.add_argument(
            "--sleep", type=float, default=4.0, help="Seconds between calls."
        )
        parser.add_argument("--refresh", action="store_true", help="Redo saved labels.")
        parser.add_argument(
            "--dry-run", action="store_true", help="Print only; save nothing."
        )
        parser.add_argument(
            "--model", default="", help="Gemini model (default: settings)."
        )

    def handle(self, *args, **options):
        model = options["model"] or settings.GEMINI_MODEL
        todo = list(
            Restaurant.pool.filter(business_status__in=(Restaurant.OPERATIONAL, ""))
            .exclude(name="")
            .order_by("place_id")
            .values("place_id", "name", "cuisine", "primary_type")
        )
        total = len(todo)
        if not options["refresh"]:
            done = {
                place_id
                for place_id, tag in DietLabel.objects.values_list(
                    "place_id", "model_name"
                )
                if diet_classify.is_current(tag)
            }
            todo = [r for r in todo if r["place_id"] not in done]
        if options["limit"]:
            todo = todo[: options["limit"]]
        self.stdout.write(f"{total} restaurants; {len(todo)} to label.")
        if not todo:
            return

        generate = options.get("generate") or diet_classify.gemini_generate(model)
        size = max(1, options["batch"])
        saved = skipped = 0
        yes = Counter()
        for start in range(0, len(todo), size):
            chunk = todo[start : start + size]  # noqa: E203 (black slice style)
            evidence = [diet_classify.build_evidence(r) for r in chunk]
            if start and options["sleep"]:
                time.sleep(options["sleep"])
            try:
                result = diet_classify.classify_batch(evidence, generate)
            except diet_classify.RateLimited:
                self.stdout.write(
                    self.style.WARNING("Gemini rate limit reached; stopping here.")
                )
                break
            except Exception as exc:  # one bad batch shouldn't stop the run
                self.stdout.write(self.style.WARNING(f"Batch failed: {exc}"))
                skipped += len(chunk)
                continue
            for row, ev in zip(chunk, evidence):
                labels = result.get(row["place_id"])
                if labels is None:
                    skipped += 1
                    continue
                diets = [k for k in diet_classify.DIET_KEYS if labels[k]]
                yes.update(diets)
                self.stdout.write(
                    f"{row['name']}: {', '.join(diets) or 'none'}"
                    f" ({len(ev['reviews'])} reviews, menu: {ev['menu_source'] or '-'})"
                )
                saved += 1
                if options["dry_run"]:
                    for key, why in labels["reasons"].items():
                        self.stdout.write(f"    {key}: {why}")
                    continue
                DietLabel.objects.update_or_create(
                    place_id=row["place_id"],
                    defaults={
                        **{k: labels[k] for k in diet_classify.DIET_KEYS},
                        "reasons": labels["reasons"],
                        "menu_source": ev["menu_source"],
                        "model_name": diet_classify.model_tag(model),
                    },
                )
        action = "Would save" if options["dry_run"] else "Saved"
        self.stdout.write(
            self.style.SUCCESS(f"{action} {saved} labels; skipped {skipped}.")
        )
        if saved:
            counts = ", ".join(f"{k} {yes[k]}" for k in diet_classify.DIET_KEYS)
            self.stdout.write(f"Diets marked yes: {counts}")
