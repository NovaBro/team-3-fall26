from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.db import connections
from django.test import TestCase

from community.keys import GOOGLE, google_key
from community.models import PlaceEnrichment, Restaurant
from nycfood.test_utils import ALL_DATABASES, make_restaurant

repair_restaurant_boroughs = import_module(
    "community.migrations.0014_repair_restaurant_boroughs"
).repair_restaurant_boroughs


class BoroughRepairTests(TestCase):
    databases = ALL_DATABASES

    def run_repair(self):
        repair_restaurant_boroughs(
            apps, SimpleNamespace(connection=connections["community"])
        )

    def test_repairs_stored_locations_before_explore_filters_the_pool(self):
        examples = [
            ("Chinese Tuxedo", "Queens", "5 Doyers St, New York, NY 10013"),
            ("Santa Chiara", "Queens", "227 West St, Brooklyn, NY 11222"),
            ("The Sandwich Board", "Bronx", "115 Eldridge St, New York, NY 10002"),
            ("El Carbonero", "Bronx", "500 E Jersey St, Elizabeth, NJ 07206, USA"),
        ]
        for place_id, (name, boro, address) in enumerate(examples):
            make_restaurant(str(place_id), name, boro=boro, address=address)
        make_restaurant("unknown", "Unknown Address", boro="Queens", address="")
        make_restaurant("inactive", "Inactive", boro="Queens", active=False)

        self.run_repair()

        fields = Restaurant.objects.order_by("place_id").values_list(
            "boro", "zipcode", "active"
        )
        self.assertEqual(
            list(fields),
            [
                ("Manhattan", "10013", True),
                ("Brooklyn", "11222", True),
                ("Manhattan", "10002", True),
                ("", "07206", False),
                ("Manhattan", "10001", False),
                ("Queens", "10001", True),
            ],
        )
        response = self.client.get("/", {"boro": "Queens"})
        places = response.context["top_picks"] + response.context["restaurants"]
        self.assertEqual([place["place_id"] for place in places], ["unknown"])

    def test_preserves_a_precise_google_borough_when_zip_crosses_a_boundary(self):
        place = make_restaurant(
            "border", address="1 Main St, New York, NY 10463", zipcode="10463"
        )
        PlaceEnrichment.objects.create(
            kind=GOOGLE,
            key=google_key(place.place_id),
            formatted_address=place.address,
            raw_json={
                "addressComponents": [
                    {"longText": "Manhattan", "types": ["sublocality_level_1"]}
                ]
            },
        )

        self.run_repair()

        place.refresh_from_db()
        self.assertEqual(place.boro, "Manhattan")
