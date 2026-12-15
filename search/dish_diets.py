"""Guess which Search diet filters a single dish name/description fits.

Heuristic only: keyword cues on the printed text. Prefer missing a tag over
tagging a meat dish as vegetarian. Used on the restaurant detail "What to
order" list and the MenuStat table — not for the restaurant-level DietLabel.
"""

from __future__ import annotations

import re

from restaurants.diet_filters import DIETS

# Word-boundary patterns; order does not matter within a group.
_LAND_MEAT = re.compile(
    r"\b("
    r"chicken|beef|pork|bacon|steak|lamb|turkey|sausage|ham|meatball|meatballs|"
    r"pepperoni|salami|duck|veal|ribs|brisket|chorizo|prosciutto|pancetta|"
    r"pastrami|wing|wings|hot\s*dog|hotdog|burger|burgers|meat|meats|"
    r"ribeye|sirloin|filet\s+mignon|carnitas|birria|shawarma|gyro|"
    r"philly|sloppy\s+joe"
    r")\b",
    re.IGNORECASE,
)
# "veggie burger" / "impossible burger" are plant; strip those before meat check.
_PLANT_BURGER = re.compile(
    r"\b(veggie|vegan|vegetarian|impossible|beyond|plant[- ]based)\s+burgers?\b",
    re.IGNORECASE,
)

_SEAFOOD = re.compile(
    r"\b("
    r"fish|salmon|tuna|shrimp|prawn|prawns|crab|lobster|clam|clams|mussel|"
    r"mussels|oyster|oysters|scallop|scallops|anchovy|anchovies|sardine|"
    r"sardines|calamari|squid|seafood|sushi|sashimi|poke|cod|halibut|"
    r"tilapia|trout|eel|octopus|crawfish|crayfish|mahi"
    r")\b",
    re.IGNORECASE,
)

_DAIRY_EGG = re.compile(
    r"\b("
    r"cheese|cheddar|mozzarella|parmesan|parmigiano|provolone|gouda|feta|"
    r"ricotta|cream|creamy|butter|buttermilk|milk|yogurt|yoghurt|egg|eggs|"
    r"mayo|mayonnaise|aioli|whey|honey|custard|ice\s*cream|gelato|whipped"
    r")\b",
    re.IGNORECASE,
)

_VEGAN_EXPLICIT = re.compile(
    r"\b(vegan|plant[- ]based)\b",
    re.IGNORECASE,
)
_VEGETARIAN_EXPLICIT = re.compile(
    r"\b(vegetarian|veggie|tofu|tempeh|falafel|seitan)\b",
    re.IGNORECASE,
)

_KETO_EXPLICIT = re.compile(
    r"\b(keto|ketogenic|low[- ]carb)\b",
    re.IGNORECASE,
)
# Keep narrow: generic "chicken" alone is not enough (Caesar, sandwiches).
_KETO_PROTEIN = re.compile(
    r"\b(steak|ribeye|sirloin|wings?|salmon|tuna|shrimp|eggs?|"
    r"omelette|omelet|bacon|avocado)\b",
    re.IGNORECASE,
)
_KETO_CARBS = re.compile(
    r"\b(bun|buns|bread|pasta|noodle|noodles|rice|potato|potatoes|fries|"
    r"pizza|tortilla|wrap|bagel|sandwich|burger|burgers|mac|macaroni|"
    r"risotto|pancake|waffle|toast|crouton|croutons)\b",
    re.IGNORECASE,
)

_HALAL = re.compile(r"\bhalal\b", re.IGNORECASE)
_KOSHER = re.compile(r"\bkosher\b", re.IGNORECASE)


def _blob(name, description=""):
    return f"{name or ''} {description or ''}".strip()


def _has_land_meat(text):
    """True if *text* names land meat (plant burgers do not count)."""
    scrubbed = _PLANT_BURGER.sub(" ", text)
    return bool(_LAND_MEAT.search(scrubbed))


def diets_for_text(name, description="", kind=""):
    """[(diet key, label)] that fit this dish text, in DIETS order.

    Nested: vegan also counts as vegetarian and pescatarian; vegetarian also
    as pescatarian when there is no land meat.

    Drinks only get tags from explicit diet words (vegan, keto, halal, …)
    so every soda is not labeled Vegetarian.
    """
    text = _blob(name, description)
    if not text:
        return []

    drink_only = (kind or "").lower() == "drink"
    land = _has_land_meat(text)
    seafood = bool(_SEAFOOD.search(text))
    dairy = bool(_DAIRY_EGG.search(text))
    vegan_explicit = bool(_VEGAN_EXPLICIT.search(text))
    veg_explicit = bool(_VEGETARIAN_EXPLICIT.search(text))

    vegan = False
    vegetarian = False
    if vegan_explicit and not land and not seafood:
        vegan = True
        vegetarian = True
    elif veg_explicit and not land and not seafood:
        vegetarian = True
    elif not drink_only and not land and not seafood:
        # No meat/seafood words: treat as vegetarian; vegan only without dairy/egg.
        vegetarian = True
        if not dairy:
            vegan = True

    pescatarian = False
    if not drink_only:
        pescatarian = (vegetarian or vegan) or (seafood and not land)
    elif vegetarian or vegan:
        pescatarian = True

    keto = False
    if _KETO_EXPLICIT.search(text):
        keto = True
    elif not drink_only and _KETO_PROTEIN.search(text) and not _KETO_CARBS.search(text):
        keto = True

    matched = {
        "vegetarian": vegetarian,
        "vegan": vegan,
        "pescatarian": pescatarian,
        "keto": keto,
        "halal": bool(_HALAL.search(text)),
        "kosher": bool(_KOSHER.search(text)),
    }
    return [(key, DIETS[key]["label"]) for key in DIETS if matched.get(key)]


def diets_for_dish(dish):
    """Same as diets_for_text using a Dish-like object with name/description/kind."""
    return diets_for_text(
        getattr(dish, "name", ""),
        getattr(dish, "description", ""),
        getattr(dish, "kind", ""),
    )
