"""Gemini diet labels: evidence, parsing, command, Search filter and panel.

Gemini is never called: the command takes a fake ``generate``.
"""

import json
from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from community.keys import GOOGLE
from community.models import DietLabel, MenuEstimate, PlaceEnrichment, PlaceReview
from nycfood.test_utils import ALL_DATABASES, make_restaurant
from search import diet_classify as dc
from search import menu_estimate as me
from search.find_food import available_diets, restaurant_rows
from search.forms import FindFoodForm
from search.menu_diet_index import clear_menu_diet_cache
from search.menustat import clear_menustat_cache
from search.models import MenuItem
from search.place_panel import panel_context

MODEL = "fake-model"


def label(place_id, tag=None, **diets):
    return DietLabel.objects.create(
        place_id=place_id, model_name=tag or dc.model_tag(MODEL), **diets
    )


def ids_in(prompt):
    return [
        json.loads(line)["id"] for line in prompt.splitlines() if line.startswith("{")
    ]


class ParseAndCleanTests(SimpleTestCase):
    def test_only_real_true_counts_and_reasons_kept_for_yes(self):
        cleaned = dc.clean_entry(
            {
                "id": "1",
                "vegetarian": True,
                "vegan": "true",
                "halal": 1,
                "reasons": {"vegetarian": "Many veggie mains", "vegan": "x"},
            }
        )
        self.assertTrue(cleaned["vegetarian"])
        self.assertFalse(cleaned["vegan"])
        self.assertFalse(cleaned["halal"])
        self.assertFalse(cleaned["kosher"])
        self.assertEqual(cleaned["reasons"], {"vegetarian": "Many veggie mains"})

    def test_bad_json_is_empty_and_unknown_ids_dropped(self):
        self.assertEqual(dc.parse_answer("not json"), {})
        text = json.dumps({"restaurants": [{"id": "1"}, {"id": "zzz"}]})
        result = dc.classify_batch([{"id": "1"}], lambda prompt: text)
        self.assertEqual(set(result), {"1"})

    def test_model_tag_carries_prompt_version(self):
        tag = dc.model_tag(MODEL)
        self.assertTrue(tag.endswith("|diet-v2"))
        self.assertTrue(dc.is_current(tag))
        self.assertFalse(dc.is_current(f"{MODEL}|diet-v1"))
        self.assertFalse(dc.is_current(f"{MODEL}|diet-v0"))
        self.assertFalse(dc.is_current(""))

    def test_prompt_lists_every_diet_and_hides_menu_source(self):
        prompt = dc.build_prompt([{"id": "1", "menu_source": "estimate"}])
        for key in dc.DIET_KEYS:
            self.assertIn(key, prompt)
        self.assertIn("suitable main-dish options", prompt)
        self.assertNotIn("menu_source", prompt.splitlines()[-1])


class EvidenceTests(TestCase):
    databases = ALL_DATABASES

    def setUp(self):
        clear_menustat_cache()
        self.addCleanup(clear_menustat_cache)

    def test_reviews_are_capped_and_clipped(self):
        place = PlaceEnrichment.objects.create(
            kind=GOOGLE, key="google:1", place_id="1"
        )
        for n in range(dc.MAX_REVIEWS + 3):
            PlaceReview.objects.create(place=place, text=f"Review {n} " + "x" * 600)
        PlaceReview.objects.create(place=place, text="")
        texts = dc.review_texts("1")
        self.assertEqual(len(texts), dc.MAX_REVIEWS)
        self.assertTrue(all(len(t) <= dc.MAX_REVIEW_CHARS for t in texts))

    def test_menustat_menu_wins_over_estimate(self):
        MenuItem.objects.create(
            restaurant="Chain X",
            year=2018,
            menu_item_id="1",
            item_name="Veggie Burger",
            food_category="Burgers",
            calories=500,
        )
        MenuEstimate.objects.create(place_id="1", items=[{"name": "Guess"}])
        evidence = dc.build_evidence({"place_id": "1", "name": "Chain X"})
        self.assertEqual(evidence["menu_source"], DietLabel.MENUSTAT)
        self.assertEqual(evidence["menu_kind"], "real")
        self.assertTrue(any("Veggie Burger" in line for line in evidence["menu"]))

    def test_estimate_used_without_menustat(self):
        MenuEstimate.objects.create(
            place_id="2",
            items=[{"name": "Falafel plate", "description": "Chickpea fritters"}],
        )
        evidence = dc.build_evidence({"place_id": "2", "name": "Local Spot"})
        self.assertEqual(evidence["menu_source"], DietLabel.ESTIMATE)
        self.assertEqual(evidence["menu_kind"], "estimated")
        self.assertEqual(evidence["menu"], ["Falafel plate. Chickpea fritters"])

    def test_no_menu(self):
        evidence = dc.build_evidence({"place_id": "3", "name": "Nowhere"})
        self.assertEqual((evidence["menu"], evidence["menu_source"]), ([], ""))


class CommandTests(TestCase):
    databases = ALL_DATABASES

    def setUp(self):
        make_restaurant("1", "Green Leaf", cuisine="Italian")
        make_restaurant("2", "Burger Barn", cuisine="American")
        self.prompts = []

    def fake(self, prompt):
        self.prompts.append(prompt)
        return json.dumps(
            {
                "restaurants": [
                    {
                        "id": rid,
                        "vegetarian": rid == "1",
                        "reasons": {"vegetarian": "Lots of veggie pasta"},
                    }
                    for rid in ids_in(prompt)
                ]
            }
        )

    def run_command(self, **options):
        out = StringIO()
        call_command(
            "classify_diets",
            generate=options.pop("generate", self.fake),
            sleep=0,
            model=MODEL,
            stdout=out,
            **options,
        )
        return out.getvalue()

    def test_saves_labels_and_skips_current_ones(self):
        out = self.run_command()
        self.assertIn("Saved 2 labels", out)
        row = DietLabel.objects.get(place_id="1")
        self.assertTrue(row.vegetarian)
        self.assertEqual(row.reasons, {"vegetarian": "Lots of veggie pasta"})
        self.assertTrue(dc.is_current(row.model_name))
        self.assertFalse(DietLabel.objects.get(place_id="2").vegetarian)

        self.assertIn("0 to label", self.run_command())

    def test_dry_run_saves_nothing(self):
        out = self.run_command(dry_run=True)
        self.assertIn("Would save 2 labels", out)
        self.assertFalse(DietLabel.objects.exists())

    def test_rate_limit_stops_cleanly(self):
        def limited(prompt):
            raise dc.RateLimited("quota")

        out = self.run_command(generate=limited)
        self.assertIn("rate limit", out)
        self.assertFalse(DietLabel.objects.exists())


class DietFilterTests(TestCase):
    databases = ALL_DATABASES

    def setUp(self):
        clear_menu_diet_cache()
        self.addCleanup(clear_menu_diet_cache)
        make_restaurant("1", "Pasta Verde", cuisine="Italian")
        make_restaurant("2", "Meat Palace", cuisine="Italian")
        make_restaurant("3", "Green Leaf", cuisine="Vegan")
        make_restaurant("4", "Old Label Grill", cuisine="American")
        label("1", vegetarian=True)
        label("2")
        label("4", tag=f"{MODEL}|diet-v1", vegetarian=True)

    def names(self, **data):
        return sorted(row["name"] for row in restaurant_rows(data))

    def test_cuisine_and_diet_combine_through_label_when_no_menu(self):
        self.assertEqual(
            self.names(cuisine=["Italian"], diet="vegetarian"), ["Pasta Verde"]
        )

    def test_older_prompt_labels_still_match_when_no_menu(self):
        """No stored menu: older DietLabel still counts for Search."""
        self.assertEqual(
            self.names(cuisine=["American"], diet="vegetarian"),
            ["Old Label Grill"],
        )

    def test_unlabeled_restaurants_fall_back_to_cuisine(self):
        self.assertEqual(self.names(diet="vegan"), ["Green Leaf"])
        self.assertEqual(
            self.names(diet="vegetarian"),
            ["Green Leaf", "Old Label Grill", "Pasta Verde"],
        )

    def test_label_overrides_fallback_cuisine(self):
        label("3", vegan=False)
        self.assertEqual(self.names(diet="vegan"), [])

    def test_halal_on_saved_search(self):
        form = FindFoodForm(
            {"types": ["restaurant"], "source": "saved", "diet": "halal"}
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(self.names(diet="halal"), [])
        DietLabel.objects.filter(place_id="2").update(halal=True)
        clear_menu_diet_cache()
        self.assertEqual(self.names(diet="halal"), ["Meat Palace"])

    def test_menu_dish_matches_diet_even_without_label(self):
        make_restaurant("5", "Spring Roll House", cuisine="Chinese")
        MenuEstimate.objects.create(
            place_id="5",
            model_name=me.model_tag("test"),
            items=[
                {
                    "name": "Vegetable Spring Rolls",
                    "description": "Cabbage and carrots",
                    "kind": "main",
                    "calories": 200,
                }
            ],
        )
        clear_menu_diet_cache()
        self.assertEqual(
            self.names(cuisine=["Chinese"], diet="vegetarian"),
            ["Spring Roll House"],
        )

    def test_meat_only_menu_ignores_vegetarian_label(self):
        """With a stored menu, DietLabel alone is not enough."""
        MenuEstimate.objects.create(
            place_id="1",
            model_name=me.model_tag("test"),
            items=[
                {
                    "name": "Chicken Parmesan",
                    "description": "Breaded chicken",
                    "kind": "main",
                    "calories": 800,
                }
            ],
        )
        clear_menu_diet_cache()
        self.assertEqual(self.names(cuisine=["Italian"], diet="vegetarian"), [])

    def test_search_page_offers_halal_pill(self):
        response = self.client.get(reverse("search:index"))
        self.assertContains(response, 'name="diet" value="halal"')

    def test_available_diets_for_cuisine(self):
        self.assertIn("vegetarian", available_diets(["Italian"]))
        self.assertNotIn("halal", available_diets(["Italian"]))
        self.assertIn("halal", available_diets(["Italian"], selected="halal"))
        self.assertIn("vegetarian", available_diets(["American"]))

    def test_diet_options_endpoint(self):
        response = self.client.get(
            reverse("search:diet_options"), {"cuisine": "Italian"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"available": available_diets(["Italian"])},
        )

    def test_search_page_greys_unavailable_diet_for_cuisine(self):
        response = self.client.get(
            reverse("search:index"), {"cuisine": "Italian", "types": "restaurant"}
        )
        self.assertContains(response, 'name="diet" value="vegetarian"')
        self.assertContains(response, 'name="diet" value="halal" disabled', html=False)
        self.assertContains(response, "is-unavailable")


class PanelTests(TestCase):
    databases = ALL_DATABASES

    def test_panel_lists_labeled_diets(self):
        make_restaurant("1", "Pasta Verde", cuisine="Italian")
        label("1", vegetarian=True, vegan=True)
        ctx = panel_context("google:1")
        self.assertEqual(ctx["diets"], ["Vegetarian", "Vegan"])

    def test_panel_hides_outdated_label(self):
        make_restaurant("1", "Pasta Verde", cuisine="Italian")
        label("1", tag=f"{MODEL}|diet-v0", vegetarian=True)
        self.assertEqual(panel_context("google:1")["diets"], [])
