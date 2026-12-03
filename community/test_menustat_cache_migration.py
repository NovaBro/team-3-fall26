from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.db import connections
from django.test import TestCase

from community.models import HealthScore, ReasonBlurb, Restaurant


class MenuStatCacheMigrationTests(TestCase):
    databases = {"community"}

    def test_invalidates_only_old_scores_for_reported_places(self):
        migration = import_module(
            "community.migrations.0015_invalidate_reported_menustat_caches"
        )
        place_ids = (*migration.REPORTED_PLACE_IDS, "unaffected-restaurant")
        for place_id in place_ids:
            Restaurant.objects.create(place_id=place_id, name="A restaurant")
            HealthScore.objects.create(place_id=place_id, score=0.1)
            ReasonBlurb.objects.create(place_id=place_id, text="Existing explanation")
        HealthScore.objects.all().update(
            computed_at=migration.MATCHING_FIX_MERGED_AT - timedelta(days=1)
        )

        editor = SimpleNamespace(connection=connections["community"])
        migration.invalidate_reported_scores(apps, editor)
        migration.invalidate_reported_scores(apps, editor)

        self.assertEqual(Restaurant.objects.count(), len(place_ids))
        self.assertQuerySetEqual(
            HealthScore.objects.values_list("place_id", flat=True),
            ["unaffected-restaurant"],
        )
        self.assertCountEqual(
            ReasonBlurb.objects.values_list("place_id", flat=True), place_ids
        )

    def test_preserves_a_reported_score_refreshed_after_the_fix(self):
        migration = import_module(
            "community.migrations.0015_invalidate_reported_menustat_caches"
        )
        score = HealthScore.objects.create(
            place_id=migration.REPORTED_PLACE_IDS[0], score=0.42
        )
        HealthScore.objects.filter(pk=score.pk).update(
            computed_at=migration.MATCHING_FIX_MERGED_AT + timedelta(seconds=1)
        )

        editor = SimpleNamespace(connection=connections["community"])
        migration.invalidate_reported_scores(apps, editor)

        score.refresh_from_db()
        self.assertEqual(score.score, 0.42)
