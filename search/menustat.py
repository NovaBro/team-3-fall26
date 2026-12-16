"""MenuStat helpers: fuzzy restaurant match, qualifying meals, calorie stats.

Linking is by normalized restaurant *name*, not CAMIS. Menus are historical
(often 2017–2018) and may not match today's offerings.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from functools import lru_cache

from django.db.models import Max

from search.models import MenuItem

MEAL_CATEGORIES = frozenset(
    {
        "Entrees",
        "Sandwiches",
        "Salads",
        "Burgers",
        "Pizza",
        "Soup",
    }
)
MIN_PROTEIN_G = 15.0
MIN_MEALS_FOR_SCORE = 3
CALORIE_SCORE_HIGH_KCAL = 200.0  # → 1.0
CALORIE_SCORE_LOW_KCAL = 800.0  # → 0.0
# Menus strictly before this year are treated as stale (medium confidence).
STALE_MENU_YEAR = 2019
# Fewer than this many qualifying meals → medium confidence.
THIN_MEAL_COUNT = 5


def normalize_name(value):
    """Casefold and strip punctuation/diacritics for fuzzy name matching."""
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(char for char in value if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


@lru_cache(maxsize=1)
def _menustat_restaurant_index():
    """Map normalized MenuStat restaurant name → canonical display name."""
    names = (
        MenuItem.objects.exclude(restaurant="")
        .values_list("restaurant", flat=True)
        .distinct()
    )
    index = {}
    for name in names:
        key = normalize_name(name)
        if key and key not in index:
            index[key] = name
    return index


def clear_menustat_cache():
    """Drop cached restaurant index (tests / after re-import)."""
    _menustat_restaurant_index.cache_clear()


# Tokens that carry no identity on their own ("Joe's" → "joe s", "The ...").
_FILLER_TOKENS = frozenset({"s", "the"})
# A Google name shorter than the chain name must carry at least this many
# distinctive characters to stand in for it ("dunkin" → "dunkin donuts" is OK;
# "joe s" → "joe s crab shack" is not).
MIN_PARTIAL_MATCH_CHARS = 5


def _contains_tokens(haystack, needle):
    """True if ``needle``'s tokens appear as a contiguous run in ``haystack``."""
    hay, sub = haystack.split(), needle.split()
    size = len(sub)
    return any(hay[i:][:size] == sub for i in range(len(hay) - size + 1))


def _is_distinctive(key):
    """True if ``key`` has enough non-filler characters for a partial match."""
    chars = sum(len(tok) for tok in key.split() if tok not in _FILLER_TOKENS)
    return chars >= MIN_PARTIAL_MATCH_CHARS


def match_menustat_restaurant_detail(name):
    """Fuzzy-match to MenuStat; return (display_name, match_kind) or (None, None).

    ``match_kind`` is ``exact``, ``prefix``, or ``contains``. Partial matches
    compare whole words only, and a Google name shorter than the chain name
    must be distinctive (so "Joe's" never becomes "Joe's Crab Shack", nor
    "Gen" "Casey's General Store"). A chain name buried mid-way in a longer
    Google name ("El Rey Del Taco") is not a match. Ambiguous matches are
    rejected.
    """
    key = normalize_name(name)
    if not key:
        return None, None
    index = _menustat_restaurant_index()
    if key in index:
        return index[key], "exact"
    distinctive = _is_distinctive(key)

    # Prefix: "mcdonalds 123" ↔ "mcdonalds", or "burger king midtown" ↔ "burger king".
    # The reverse ("dunkin" → "dunkin donuts") needs a distinctive Google name.
    prefix_hits = [
        display
        for norm, display in index.items()
        if key.startswith(norm + " ") or (distinctive and norm.startswith(key + " "))
    ]
    unique_prefix = list(dict.fromkeys(prefix_hits))
    if len(unique_prefix) == 1:
        return unique_prefix[0], "prefix"

    # Contains: whole-word Google name inside the chain name
    # ("capital grille" → "the capital grille").
    contains_hits = (
        [display for norm, display in index.items() if _contains_tokens(norm, key)]
        if distinctive
        else []
    )
    unique_contains = list(dict.fromkeys(contains_hits))
    if len(unique_contains) == 1:
        return unique_contains[0], "contains"
    return None, None


def match_menustat_restaurant(name):
    """Fuzzy-match an Google restaurant name to a MenuStat restaurant label.

    Exact normalized match first; otherwise a single unambiguous prefix or
    contains hit. Returns the MenuStat ``restaurant`` string, or None.
    """
    matched, _kind = match_menustat_restaurant_detail(name)
    return matched


def qualifying_meals(restaurant_name):
    """Return deduplicated qualifying meal rows for a MenuStat restaurant name.

    Filters: meal categories, protein ≥ 15 g, not kids' meal, calories present,
    latest year for that restaurant. One row per item_name (lowest calories).
    """
    if not restaurant_name:
        return []
    years = MenuItem.objects.filter(restaurant=restaurant_name).aggregate(
        latest=Max("year")
    )
    latest = years["latest"]
    if latest is None:
        return []

    rows = (
        MenuItem.objects.filter(
            restaurant=restaurant_name,
            year=latest,
            food_category__in=MEAL_CATEGORIES,
            kids_meal=False,
            calories__isnull=False,
            protein__gte=MIN_PROTEIN_G,
        )
        .exclude(item_name="")
        .order_by("item_name", "calories")
    )
    by_name = {}
    for row in rows:
        if row.item_name not in by_name:
            by_name[row.item_name] = row
    return list(by_name.values())


def median_meal_calories(restaurant_name):
    """Median calories among qualifying meals, or None if too few meals."""
    meals = qualifying_meals(restaurant_name)
    if len(meals) < MIN_MEALS_FOR_SCORE:
        return None
    return statistics.median(float(m.calories) for m in meals)


def calorie_score_from_median(median):
    """Map median kcal to [0, 1]: 200 → 1.0, 800 → 0.0."""
    if median is None:
        return None
    try:
        value = float(median)
    except (TypeError, ValueError):
        return None
    span = CALORIE_SCORE_LOW_KCAL - CALORIE_SCORE_HIGH_KCAL
    return max(0.0, min(1.0, (CALORIE_SCORE_LOW_KCAL - value) / span))


def menu_nutrition_for_name(name):
    """Resolve fuzzy match → nutrition link dict, or None if unlinked/insufficient.

    Keys: ``score`` (0–1), ``match_kind``, ``menu_year``, ``meal_count``,
    ``menustat_name``, ``median_calories``.
    """
    matched, kind = match_menustat_restaurant_detail(name)
    if not matched:
        return None
    meals = qualifying_meals(matched)
    if len(meals) < MIN_MEALS_FOR_SCORE:
        return None
    median = statistics.median(float(m.calories) for m in meals)
    score = calorie_score_from_median(median)
    if score is None:
        return None
    return {
        "score": score,
        "match_kind": kind,
        "menu_year": meals[0].year,
        "meal_count": len(meals),
        "menustat_name": matched,
        "median_calories": median,
    }


def calorie_score_for_name(name):
    """Resolve fuzzy match → median → score, or None if unlinked/insufficient."""
    info = menu_nutrition_for_name(name)
    return None if info is None else info["score"]


def top_low_calorie_meals(name, limit=5):
    """Top-*limit* lowest-calorie qualifying meals for a fuzzy-matched name."""
    matched = match_menustat_restaurant(name)
    if not matched:
        return [], None
    meals = qualifying_meals(matched)
    meals.sort(key=lambda m: (m.calories is None, m.calories or 0, m.item_name))
    return meals[:limit], matched
