from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from search.forms import origin_for_place
from search.nyc_places import place_origin, suggest_places


class NycPlacesTests(SimpleTestCase):
    def test_suggest_starts_with_word(self):
        names = [item["name"] for item in suggest_places("washington sq")]
        self.assertEqual(names[0], "Washington Square Park")

    def test_suggest_needs_two_letters(self):
        self.assertEqual(suggest_places("w"), [])

    def test_listed_place_has_origin(self):
        self.assertIsNotNone(place_origin("  washington   square park "))


class OriginForPlaceTests(TestCase):
    def test_listed_place_skips_google(self):
        with mock.patch("restaurants.places.locate_place") as locate:
            origin, error = origin_for_place("Washington Square Park")
        locate.assert_not_called()
        self.assertIsNone(error)
        self.assertAlmostEqual(origin[0], 40.7308, places=3)

    def test_new_jersey_match_is_rejected(self):
        match = {"lat": 40.7178, "lng": -74.0431, "address": "Jersey City, NJ 07302"}
        with mock.patch("restaurants.places.locate_place", return_value=match):
            origin, error = origin_for_place("Exchange Place NJ test")
        self.assertIsNone(origin)
        self.assertIn("New York City", error)

    def test_place_suggest_endpoint(self):
        response = self.client.get(reverse("search:place_suggest"), {"q": "union"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["items"][0]["name"], "Union Square")
