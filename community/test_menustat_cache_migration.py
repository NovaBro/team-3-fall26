from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.db import connections
from django.test import TestCase

from community.models import HealthScore, ReasonBlurb, Restaurant


class MenuStatCacheMigrationTests(TestCase):
    databases = {"community"}

    def test_invalidates_only_the_reported_derived_rows_and_is_idempotent(self):
        migration = import_module(
            "community.migrations.0015_invalidate_reported_menustat_caches"
        )
        place_ids = (*migration.REPORTED_PLACE_IDS, "unaffected-restaurant")
        for place_id in place_ids:
            Restaurant.objects.create(place_id=place_id, name="A restaurant")
            HealthScore.objects.create(place_id=place_id, score=0.1)
            ReasonBlurb.objects.create(place_id=place_id, text="Existing explanation")

        editor = SimpleNamespace(connection=connections["community"])
        migration.invalidate_reported_caches(apps, editor)
        migration.invalidate_reported_caches(apps, editor)

        self.assertEqual(Restaurant.objects.count(), len(place_ids))
        self.assertQuerySetEqual(
            HealthScore.objects.values_list("place_id", flat=True),
            ["unaffected-restaurant"],
        )
        self.assertQuerySetEqual(
            ReasonBlurb.objects.values_list("place_id", flat=True),
            ["unaffected-restaurant"],
        )
