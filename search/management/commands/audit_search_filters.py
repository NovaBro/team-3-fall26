"""Report Search filter combinations that match nothing in the local pool.

Walks single-value combinations for restaurants, farmers markets and groceries
(saved data only) and prints those with zero hits. Always exits 0 — this is
discovery, not a CI gate.

Usage:
    python manage.py audit_search_filters
    python manage.py audit_search_filters --kind restaurants --progress
"""

from django.core.management.base import BaseCommand, CommandError

from search.filter_audit import (
    ALL_KINDS,
    audit_empty_combinations,
    format_params,
)


class Command(BaseCommand):
    help = (
        "List Search filter combinations that return no results "
        "(saved pool only; report-only)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--kind",
            action="append",
            choices=ALL_KINDS,
            dest="kinds",
            help="Limit to one or more kinds (repeatable).",
        )
        parser.add_argument(
            "--progress",
            action="store_true",
            help="Print a progress line every 100 combinations checked.",
        )

    def handle(self, *args, **options):
        kinds = options["kinds"] or None
        if kinds:
            unknown = set(kinds) - set(ALL_KINDS)
            if unknown:
                raise CommandError(f"Unknown kind(s): {', '.join(sorted(unknown))}")

        def progress(checked, kind, params):
            if options["progress"] and checked % 100 == 0:
                self.stdout.write(
                    f"… checked {checked:,} ({kind}: {format_params(params)})"
                )

        result = audit_empty_combinations(
            kinds=kinds, progress=progress if options["progress"] else None
        )

        self.stdout.write(
            f"Checked {result.checked:,} combinations; "
            f"{len(result.empties):,} empty."
        )
        for case in result.empties:
            self.stdout.write(f"EMPTY [{case.kind}] {case.label}")
        if not result.empties:
            self.stdout.write("No empty combinations found.")
