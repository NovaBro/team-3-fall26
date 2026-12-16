from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.db import connections
from django.test import TestCase

from community.models import Restaurant
from nycfood.test_utils import ALL_DATABASES, make_restaurant

migration = import_module("community.migrations.0018_vietnamese_cuisine_label")


class VietnameseCuisineLabelMigrationTests(TestCase):
    databases = ALL_DATABASES

    def schema(self):
        return SimpleNamespace(connection=connections["community"])

    def test_rewrites_southeast_asian_to_vietnamese_and_back(self):
        make_restaurant("1", "Pho Viet Nam", cuisine="Southeast Asian")
        make_restaurant("2", "Already Vietnamese", cuisine="Vietnamese")
        make_restaurant("3", "Italian Place", cuisine="Italian")

        migration.rewrite_southeast_asian_to_vietnamese(apps, self.schema())
        self.assertEqual(
            list(
                Restaurant.objects.order_by("place_id").values_list(
                    "place_id", "cuisine"
                )
            ),
            [
                ("1", "Vietnamese"),
                ("2", "Vietnamese"),
                ("3", "Italian"),
            ],
        )

        migration.rewrite_vietnamese_to_southeast_asian(apps, self.schema())
        self.assertEqual(
            list(
                Restaurant.objects.order_by("place_id").values_list(
                    "place_id", "cuisine"
                )
            ),
            [
                ("1", "Southeast Asian"),
                ("2", "Southeast Asian"),
                ("3", "Italian"),
            ],
        )
