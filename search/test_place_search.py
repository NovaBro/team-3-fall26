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
    databases = {"default", "community", "users"}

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


class OriginForPlaceGoogleTests(TestCase):
    databases = {"default", "community", "users"}

    def setUp(self):
        from django.core.cache import cache

        cache.clear()

    def test_google_match_in_nyc_is_cached(self):
        match = {"lat": 40.7411, "lng": -73.9897, "address": "Flatiron, New York, NY"}
        with mock.patch(
            "restaurants.places.locate_place", return_value=match
        ) as locate:
            first = origin_for_place("Some Bakery on 5th")
            second = origin_for_place("some bakery on 5th")
        self.assertEqual(first, ((40.7411, -73.9897), None))
        self.assertEqual(second, first)
        locate.assert_called_once()

    def test_google_no_match(self):
        with mock.patch("restaurants.places.locate_place", return_value=None):
            origin, error = origin_for_place("Nowhere Place")
        self.assertIsNone(origin)
        self.assertIn("couldn't find that place", error)

    def test_google_unavailable(self):
        from restaurants.places import PlacesError

        with mock.patch(
            "restaurants.places.locate_place", side_effect=PlacesError("down")
        ):
            origin, error = origin_for_place("Somewhere Else")
        self.assertIsNone(origin)
        self.assertIn("Try a ZIP code", error)

    def test_unknown_zip(self):
        origin, error = origin_for_place("99999")
        self.assertIsNone(origin)
        self.assertIn("ZIP code", error)


class SortMenuTests(SimpleTestCase):
    def test_marks_the_chosen_line(self):
        from search.views import _sort_menu

        menu = _sort_menu("price", "desc")
        self.assertEqual(menu["label"], "Price: high to low")
        self.assertEqual(sum(item["on"] for item in menu["items"]), 1)

    def test_unknown_order_falls_back_to_the_field(self):
        from search.views import _sort_menu

        menu = _sort_menu("distance", "desc")
        self.assertEqual(menu["label"], "Distance: nearest first")
        self.assertFalse(any(item["on"] for item in menu["items"]))


class PlaceSearchPageTests(TestCase):
    databases = {"default", "community", "users"}

    def test_place_name_sets_the_location_label(self):
        response = self.client.get(
            "/search/", {"zip": "Washington Square Park", "distance": "1"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Near Washington Square Park")

    def test_unknown_place_shows_one_error(self):
        with mock.patch("restaurants.places.locate_place", return_value=None):
            response = self.client.get(
                "/search/", {"zip": "Nowhere Place", "distance": "1"}
            )
        self.assertContains(response, "find that place in New York City")
        self.assertNotContains(response, "to filter by distance")
