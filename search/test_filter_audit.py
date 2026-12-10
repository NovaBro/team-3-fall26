"""CI-safe tests for the Search filter empty-result audit helpers."""

from django.core.management import call_command
from django.test import SimpleTestCase

from search.filter_audit import (
    ALL_KINDS,
    KIND_GROCERIES,
    KIND_MARKETS,
    KIND_RESTAURANTS,
    apply_dimension,
    audit_empty_combinations,
    count_matches,
    dimension_values,
    format_params,
    iter_filter_cases,
)
from search.forms import FARMERS_MARKET, GROCERY, RESTAURANT, SAVED
from search.test_find_food import FindFoodData


class FilterAuditMatrixTests(SimpleTestCase):
    def test_all_kinds_are_documented(self):
        self.assertEqual(
            set(ALL_KINDS), {KIND_RESTAURANTS, KIND_MARKETS, KIND_GROCERIES}
        )

    def test_restaurant_dimensions_include_every_diet(self):
        _fixed, dimensions = dimension_values(KIND_RESTAURANTS)
        by_name = dict(dimensions)
        self.assertIn("diet", by_name)
        self.assertIn("halal", by_name["diet"])
        self.assertIn("kosher", by_name["diet"])
        self.assertIn("vegan", by_name["diet"])
        self.assertEqual(by_name["diet"][0], "")

    def test_restaurant_fixed_params_are_saved_restaurants_only(self):
        fixed, dimensions = dimension_values(KIND_RESTAURANTS)
        self.assertEqual(fixed["types"], [RESTAURANT])
        self.assertEqual(fixed["source"], SAVED)
        self.assertEqual(
            [name for name, _values in dimensions],
            [
                "area",
                "cuisine",
                "diet",
                "avoid",
                "price",
                "min_rating",
                "min_health",
            ],
        )

    def test_market_and_grocery_dimensions(self):
        market_fixed, market_dims = dimension_values(KIND_MARKETS)
        self.assertEqual(market_fixed["types"], [FARMERS_MARKET])
        self.assertEqual(
            [name for name, _values in market_dims],
            ["area", "day", "market_time"],
        )

        grocery_fixed, grocery_dims = dimension_values(KIND_GROCERIES)
        self.assertEqual(grocery_fixed["types"], [GROCERY])
        self.assertEqual([name for name, _values in grocery_dims], ["area"])

    def test_iter_filter_cases_grocery_covers_each_borough(self):
        cases = list(iter_filter_cases(KIND_GROCERIES))
        # omit + 5 boroughs
        self.assertEqual(len(cases), 6)
        areas = {
            tuple(case.get("area", [])) if "area" in case else () for case in cases
        }
        self.assertEqual(
            areas,
            {
                (),
                ("Bronx",),
                ("Brooklyn",),
                ("Manhattan",),
                ("Queens",),
                ("Staten Island",),
            },
        )

    def test_apply_dimension_omits_empty_and_wraps_multi(self):
        base = {"types": [RESTAURANT], "source": SAVED}
        with_area = apply_dimension(base, "area", "Queens")
        self.assertEqual(with_area["area"], ["Queens"])
        without = apply_dimension(with_area, "area", "")
        self.assertNotIn("area", without)
        with_diet = apply_dimension(base, "diet", "vegan")
        self.assertEqual(with_diet["diet"], "vegan")

    def test_format_params_is_stable(self):
        label = format_params(
            {
                "types": [RESTAURANT],
                "source": SAVED,
                "area": ["Queens"],
                "cuisine": ["Mexican"],
            }
        )
        self.assertEqual(
            label, "area=Queens&cuisine=Mexican&source=saved&types=restaurant"
        )


class FilterAuditCountTests(FindFoodData):
    def test_count_matches_known_hits(self):
        self.assertGreater(count_matches({"types": [RESTAURANT], "source": SAVED}), 0)
        self.assertEqual(
            count_matches(
                {
                    "types": [RESTAURANT],
                    "source": SAVED,
                    "cuisine": ["Mexican"],
                }
            ),
            1,
        )
        self.assertEqual(
            count_matches(
                {
                    "types": [RESTAURANT],
                    "source": SAVED,
                    "area": ["Bronx"],
                }
            ),
            0,
        )

    def test_audit_reports_empty_and_skips_non_empty(self):
        result = audit_empty_combinations(kinds=[KIND_RESTAURANTS, KIND_GROCERIES])
        empty_labels = {case.label for case in result.empties}

        self.assertIn(
            "area=Bronx&source=saved&types=restaurant",
            empty_labels,
        )
        # Brooklyn has Joe's Pizza — the borough alone must not be empty.
        self.assertNotIn(
            "area=Brooklyn&source=saved&types=restaurant",
            empty_labels,
        )
        self.assertIn(
            "area=Queens&source=saved&types=grocery",
            empty_labels,
        )
        self.assertNotIn(
            "area=Brooklyn&source=saved&types=grocery",
            empty_labels,
        )
        self.assertGreater(result.checked, 0)

    def test_audit_prunes_deeper_filters_under_empty_area(self):
        result = audit_empty_combinations(kinds=[KIND_RESTAURANTS])
        # Bronx alone is empty, so no Bronx+cuisine leaf should appear.
        bronx_deeper = [
            case
            for case in result.empties
            if case.params.get("area") == ["Bronx"] and "cuisine" in case.params
        ]
        self.assertEqual(bronx_deeper, [])

    def test_management_command_reports_empties(self):
        out = self._stdout()
        call_command("audit_search_filters", kind=["groceries"], stdout=out)
        text = out.getvalue()
        self.assertIn("empty", text.lower())
        self.assertIn("EMPTY [groceries]", text)
        self.assertIn("area=Queens", text)

    def _stdout(self):
        from io import StringIO

        return StringIO()
