"""Per-dish diet tags from name/description keywords."""

from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from community.models import DietLabel, MenuEstimate
from nycfood.test_utils import ALL_DATABASES, make_restaurant
from search import diet_classify as dc
from search import menu_estimate as me
from search import what_to_order as wto
from search.dish_diets import dish_supports_diet, diets_for_text


def keys(name, description="", kind=""):
    return [key for key, _label in diets_for_text(name, description, kind)]


class HeuristicTests(SimpleTestCase):
    def test_explicit_vegan_nests_vegetarian_and_pescatarian(self):
        self.assertEqual(
            keys("Vegan Buddha Bowl"),
            ["vegetarian", "vegan", "pescatarian"],
        )

    def test_chicken_is_not_vegetarian(self):
        self.assertEqual(keys("Chicken Caesar"), [])

    def test_salmon_is_pescatarian_not_vegetarian(self):
        self.assertEqual(keys("Grilled Salmon"), ["pescatarian", "keto"])
        self.assertNotIn("vegetarian", keys("Grilled Salmon"))

    def test_halal_from_name(self):
        self.assertIn("halal", keys("Halal Gyro"))

    def test_kosher_from_name(self):
        self.assertIn("kosher", keys("Kosher Bagel"))

    def test_veggie_burger_is_vegetarian_not_meat(self):
        self.assertEqual(
            keys("Veggie Burger"),
            ["vegetarian", "pescatarian"],
        )

    def test_cheese_blocks_vegan_not_vegetarian(self):
        self.assertEqual(
            keys("Margherita Pizza", "fresh mozzarella"),
            ["vegetarian", "pescatarian"],
        )

    def test_drinks_need_explicit_diet_words(self):
        self.assertEqual(keys("Iced Tea", kind="drink"), [])
        self.assertEqual(
            keys("Vegan Smoothie", kind="drink"), ["vegetarian", "vegan", "pescatarian"]
        )

    def test_keto_explicit(self):
        self.assertIn("keto", keys("Keto Bowl"))

    def test_mapo_tofu_ignores_description_pork_for_vegetarian(self):
        tagged = keys(
            "Mapo Tofu",
            "Soft tofu and minced pork in a spicy chili bean sauce.",
        )
        self.assertEqual(tagged, ["vegetarian", "pescatarian"])
        self.assertNotIn("vegan", tagged)

    def test_meat_in_veg_classic_name_still_blocks(self):
        self.assertNotIn("vegetarian", keys("Chicken Mapo Tofu"))
        self.assertNotIn("vegetarian", keys("Beef Tofu"))

    def test_dish_supports_diet_is_stricter_than_display_tags(self):
        self.assertTrue(
            dish_supports_diet(
                "Mapo Tofu",
                "Soft tofu and minced pork in a spicy chili bean sauce.",
                "vegetarian",
            )
        )
        self.assertFalse(dish_supports_diet("Chicken Caesar", "", "vegetarian"))
        self.assertFalse(dish_supports_diet("French Fries", "", "vegetarian"))
        self.assertTrue(dish_supports_diet("Vegan Buddha Bowl", "", "vegan"))
        self.assertFalse(dish_supports_diet("Mapo Tofu", "", "vegan"))
        self.assertTrue(dish_supports_diet("Grilled Salmon", "", "pescatarian"))
        self.assertTrue(dish_supports_diet("Halal Gyro", "", "halal"))

    def test_spare_rib_tips_not_vegetarian(self):
        """Singular 'rib' must count as meat (Tien Chu: Spare Rib Tips…)."""
        name = "Spare Rib Tips w. Garlic Sauce"
        self.assertEqual(keys(name), [])
        self.assertFalse(dish_supports_diet(name, "", "vegetarian"))
        self.assertFalse(dish_supports_diet(name, "", "vegan"))
        self.assertFalse(dish_supports_diet(name, "", "pescatarian"))


class WhatToOrderDietTagTests(TestCase):
    databases = ALL_DATABASES

    def test_build_attaches_diets_and_fragment_renders_tags(self):
        make_restaurant("p1", "Green Spot", cuisine="American")
        MenuEstimate.objects.create(
            place_id="p1",
            model_name=me.model_tag("test"),
            items=[
                {
                    "name": "Vegan Buddha Bowl",
                    "description": "Tofu and greens",
                    "kind": "main",
                    "calories": 420,
                },
                {
                    "name": "Chicken Wings",
                    "description": "",
                    "kind": "main",
                    "calories": 600,
                },
            ],
        )
        result = wto.build("Green Spot", None, None, "Green Spot", place_id="p1")
        by_name = {d.name: d for g in result.groups for d in g.dishes}
        self.assertIn("vegan", [k for k, _ in by_name["Vegan Buddha Bowl"].diets])
        wing_keys = [k for k, _ in by_name["Chicken Wings"].diets]
        self.assertNotIn("vegetarian", wing_keys)
        self.assertNotIn("vegan", wing_keys)

        html = render_to_string("search/_what_to_order.html", {"result": result})
        self.assertIn("menu-tag--diet", html)
        self.assertIn("Vegan", html)
        self.assertIn("Vegetarian", html)

    def test_detail_page_menustat_table_shows_diet_tags(self):
        from search.models import MenuItem
        from search.menustat import clear_menustat_cache

        clear_menustat_cache()
        self.addCleanup(clear_menustat_cache)
        make_restaurant("p2", "Chain Veg", cuisine="American")
        MenuItem.objects.create(
            restaurant="Chain Veg",
            year=2018,
            menu_item_id="1",
            item_name="Veggie Salad Bowl",
            food_category="Salads",
            calories=350,
            protein=18,
        )
        response = self.client.get(reverse("search:restaurant_detail", args=["p2"]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "menu-tag--diet")
        self.assertContains(response, "Vegetarian")

    def test_detail_page_shows_restaurant_diet_label(self):
        make_restaurant("p3", "Lichee Spot", cuisine="Chinese")
        DietLabel.objects.create(
            place_id="p3",
            model_name="fake-model|diet-v1",
            vegetarian=True,
            reasons={"vegetarian": "Mapo Tofu and spring rolls"},
        )
        self.assertIsNotNone(dc.label_for_display("p3"))
        response = self.client.get(reverse("search:restaurant_detail", args=["p3"]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Diet options:")
        self.assertContains(response, "Vegetarian")
        self.assertContains(response, "AI-classified")
