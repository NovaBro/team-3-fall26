"""Guess which Search diet filters a single dish name/description fits.

Heuristic only: keyword cues on the printed text. Prefer missing a tag over
tagging a meat dish as vegetarian. Used on the restaurant detail "What to
order" list and the MenuStat table — not for the restaurant-level DietLabel.

Plant-classic dish names (tofu, vegetable, …) are tagged vegetarian from the
name even when an estimated description mentions meat, so dish chips line up
with restaurant DietLabel reasons that cite those dishes.
"""

from __future__ import annotations

import re

from restaurants.diet_filters import DIETS

# Word-boundary patterns; order does not matter within a group.
_LAND_MEAT = re.compile(
    r"\b("
    r"chicken|beef|pork|bacon|steak|lamb|turkey|sausage|ham|meatball|meatballs|"
    r"pepperoni|salami|duck|veal|ribs?|brisket|chorizo|prosciutto|pancetta|"
    r"pastrami|wing|wings|hot\s*dog|hotdog|burger|burgers|meat|meats|"
    r"ribeye|sirloin|filet\s+mignon|carnitas|birria|shawarma|gyro|"
    r"char\s*siu|philly|sloppy\s+joe"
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
# Dish names Search/Gemini often treat as vegetarian options even when an
# estimated description bolts on meat (e.g. Mapo Tofu with minced pork).
_VEG_CLASSIC_NAME = re.compile(
    r"\b("
    r"tofu|tempeh|falafel|seitan|mapo|buddha|vegetables?|veggie|vegetarian|"
    r"vegan|plant[- ]based|eggplant|aubergine|garden\s+salad|caprese"
    r")\b",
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


def _has_seafood(text):
    return bool(_SEAFOOD.search(text or ""))


def diets_for_text(name, description="", kind=""):
    """[(diet key, label)] that fit this dish text, in DIETS order.

    Nested: vegan also counts as vegetarian and pescatarian; vegetarian also
    as pescatarian when there is no land meat.

    Plant-classic names (tofu, vegetable, …) ignore meat/seafood that appears
    only in the description. Drinks only get tags from explicit diet words.
    """
    name = name or ""
    description = description or ""
    text = _blob(name, description)
    if not text:
        return []

    drink_only = (kind or "").lower() == "drink"
    name_classic = bool(_VEG_CLASSIC_NAME.search(name))
    name_land = _has_land_meat(name)
    name_seafood = _has_seafood(name)
    land_full = _has_land_meat(text)
    seafood_full = _has_seafood(text)

    # Classic plant names: description-only meat does not block vegetarian.
    # Vegan still looks at the full text (pork in the description blocks vegan).
    if name_classic and not name_land and not name_seafood:
        land = False
        seafood = False
    else:
        land = land_full
        seafood = seafood_full

    dairy = bool(_DAIRY_EGG.search(text))
    vegan_explicit = bool(_VEGAN_EXPLICIT.search(text))
    veg_explicit = bool(_VEGETARIAN_EXPLICIT.search(text))

    vegan = False
    vegetarian = False

    if drink_only:
        if not land_full and not seafood_full:
            if vegan_explicit:
                vegan, vegetarian = True, True
            elif veg_explicit:
                vegetarian = True
    elif not land and not seafood:
        vegetarian = True
        # Vegan needs a clean full text. Tofu/falafel (veg_explicit) stay
        # vegetarian-only unless the dish says vegan; vegetable / plain
        # no-meat dishes can be vegan when there is no dairy.
        if not land_full and not seafood_full and not dairy:
            if vegan_explicit or not veg_explicit:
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


def dish_supports_diet(name, description="", diet="", kind=""):
    """True if this dish should count for Search inclusion under ``diet``.

    Stricter than ``diets_for_text``: plain no-meat dishes (fries, cookies) do
    not count as vegetarian. Needs a positive plant/diet cue in the name (or
    explicit vegan/halal/kosher/keto words).
    """
    if diet not in DIETS:
        return False
    name = name or ""
    description = description or ""
    text = _blob(name, description)
    if not text:
        return False

    drink_only = (kind or "").lower() == "drink"
    name_land = _has_land_meat(name)
    name_seafood = _has_seafood(name)
    seafood_full = _has_seafood(text)
    vegan_explicit = bool(_VEGAN_EXPLICIT.search(text))
    veg_explicit = bool(
        _VEGETARIAN_EXPLICIT.search(name) or _VEGETARIAN_EXPLICIT.search(text)
    )
    name_classic = bool(_VEG_CLASSIC_NAME.search(name))

    # Positive plant cue without meat/seafood in the dish name.
    plant_support = (name_classic or veg_explicit or vegan_explicit) and (
        not name_land and not name_seafood
    )

    if diet == "vegetarian":
        if drink_only and not (vegan_explicit or veg_explicit):
            return False
        return plant_support

    if diet == "vegan":
        # Search vegan needs an explicit vegan / plant-based cue (not plain tofu).
        if drink_only and not vegan_explicit:
            return False
        return bool(vegan_explicit and not name_land and not name_seafood)

    if diet == "pescatarian":
        if plant_support:
            return True
        # Seafood dish without land meat in the name.
        return bool((name_seafood or seafood_full) and not name_land)

    if diet == "keto":
        if _KETO_EXPLICIT.search(text):
            return True
        if drink_only:
            return False
        return bool(_KETO_PROTEIN.search(text) and not _KETO_CARBS.search(text))

    if diet == "halal":
        return bool(_HALAL.search(text))

    if diet == "kosher":
        return bool(_KOSHER.search(text))

    return False
