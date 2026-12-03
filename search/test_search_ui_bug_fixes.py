"""Regression tests for the Search / review / score bug reports (#206, #172)."""

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from accounts.models import UserProfile
from community.models import HealthScore
from nycfood.test_utils import ALL_DATABASES, make_restaurant
from search.find_food import available_health_thresholds


class HealthThresholdTests(TestCase):
    databases = ALL_DATABASES

    def test_no_scores_offers_no_threshold(self):
        self.assertEqual(available_health_thresholds(), [])

    def test_only_reachable_thresholds_are_offered(self):
        HealthScore.objects.create(place_id="a", score=0.72)
        self.assertEqual(available_health_thresholds(), [40, 70])

    def test_selected_threshold_stays_selectable(self):
        HealthScore.objects.create(place_id="a", score=0.5)
        self.assertEqual(available_health_thresholds("85"), [40, 85])

    def test_search_page_hides_unreachable_options(self):
        HealthScore.objects.create(place_id="a", score=0.5)
        response = self.client.get(reverse("search:index"))
        self.assertEqual(response.context["health_thresholds"], [40])
        self.assertNotContains(response, "85+")


class PanelHealthMatchesPageTests(TestCase):
    databases = ALL_DATABASES

    def test_panel_and_page_show_the_same_health_score(self):
        make_restaurant("p1", "Green Bowl")
        HealthScore.objects.create(place_id="p1", score=0.9)
        user = User.objects.create_user("lee", "lee@example.com", "pw-12345!")
        UserProfile.objects.create(user=user)
        self.client.force_login(user)
        panel = self.client.get(reverse("search:place_panel"), {"key": "google:p1"})
        page = self.client.get(reverse("search:restaurant_detail", args=["p1"]))
        shown = round(page.context["healthiness_score"])
        self.assertContains(panel, f"<span>{shown}</span>")
        self.assertTrue(0 <= shown <= 100)
