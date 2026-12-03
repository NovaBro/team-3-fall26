"""Regression tests for the Home / account bug reports (#183, #173, #174)."""

from django.contrib.auth.models import User
from django.db.models import Value
from django.test import TestCase
from django.urls import reverse

from accounts.models import UserProfile
from community.models import RecommendationFeedback
from nycfood.test_utils import ALL_DATABASES, make_restaurant
from search import views


class ExploreBugTests(TestCase):
    databases = ALL_DATABASES

    def explore_names(self, **params):
        response = self.client.get(reverse("search:home"), params)
        return [row["name"] for row in response.context["page_obj"].object_list]

    def test_chain_is_listed_once_on_the_home_page(self):
        for n in range(3):
            make_restaurant(f"s{n}", "Sweetgreen", rating=4.0 + n / 10)
        make_restaurant("other", "Corner Cafe")
        response = self.client.get(reverse("search:home"))
        names = [pick["name"] for pick in response.context["top_picks"]]
        names += [row["name"] for row in response.context["page_obj"].object_list]
        self.assertEqual(names.count("Sweetgreen"), 1)

    def test_chain_in_top_picks_is_not_repeated_in_explore(self):
        make_restaurant("a", "Dig")
        make_restaurant("b", "Dig", street="9 Side St")
        response = self.client.get(reverse("search:home"))
        picked = {pick["name"] for pick in response.context["top_picks"]}
        explore = [row["name"] for row in response.context["page_obj"].object_list]
        self.assertFalse(picked & set(explore))

    def test_unnamed_rows_are_not_merged(self):
        make_restaurant("n1", "")
        make_restaurant("n2", "")
        rows = views._one_per_chain(
            views.Restaurant.pool.all().annotate(rank=Value(1.0), order_key=Value(0))
        )
        self.assertEqual(rows.count(), 2)

    def test_not_interested_place_is_gone_from_explore(self):
        user = User.objects.create_user("lee", "lee@example.com", "pw-12345!")
        UserProfile.objects.create(user=user)
        for n in range(6):
            make_restaurant(f"p{n}", f"Place {n}")
        RecommendationFeedback.objects.create(
            user_id=user.pk,
            place_id="p5",
            name="Place 5",
            cuisine="American",
            value=RecommendationFeedback.NOT_INTERESTED,
        )
        self.client.force_login(user)
        response = self.client.get(reverse("search:home"))
        shown = {pick["name"] for pick in response.context["top_picks"]}
        shown |= {row["name"] for row in response.context["page_obj"].object_list}
        self.assertNotIn("Place 5", shown)


class SignedInCachingTests(TestCase):
    databases = ALL_DATABASES

    def test_signed_in_pages_are_not_cacheable(self):
        user = User.objects.create_user("lee", "lee@example.com", "pw-12345!")
        self.client.force_login(user)
        response = self.client.get(reverse("search:home"))
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_anonymous_pages_are_left_alone(self):
        response = self.client.get(reverse("search:home"))
        self.assertNotIn("no-store", response.headers.get("Cache-Control", ""))

    def test_logout_response_is_not_marked(self):
        user = User.objects.create_user("lee", "lee@example.com", "pw-12345!")
        self.client.force_login(user)
        response = self.client.post(reverse("accounts:logout"))
        self.assertNotIn("no-store", response.headers.get("Cache-Control", ""))
