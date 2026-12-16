"""Enumerate Search filter combinations and find ones with zero matches.

Runs against whatever databases Django is configured to use (the real
imported pool when invoked via ``manage.py audit_search_filters``). This is
a discovery tool: empty combinations are reported, never treated as failures.
"""

from dataclasses import dataclass
from urllib.parse import urlencode

from restaurants.diet_filters import ALLERGY_CHOICES, DIETS
from restaurants.forms import (
    AREA_CHOICES,
    CUISINE_CHOICES,
    MIN_RATING_CHOICES,
    PRICE_CHOICES,
)
from search.find_food import farmers_market_items, grocery_items, restaurant_rows
from search.forms import (
    DAY_CHOICES,
    FARMERS_MARKET,
    GOOGLE,
    GROCERY,
    RESTAURANT,
    SAVED,
    FindFoodForm,
)

# Multi-select form fields: single-value audit stores one choice as a one-item list.
MULTI_FIELDS = frozenset({"types", "area", "cuisine", "price", "avoid"})

KIND_RESTAURANTS = "restaurants"
KIND_MARKETS = "markets"
KIND_GROCERIES = "groceries"
ALL_KINDS = (KIND_RESTAURANTS, KIND_MARKETS, KIND_GROCERIES)


def _omit_plus_choices(choices):
    """Empty string (omit filter) plus every non-empty choice value."""
    return ["", *[value for value, _label in choices if value]]


def _saved_diet_choices():
    """Every diet: saved restaurants match them all through DietLabel."""
    return [("", "Any"), *[(key, diet["label"]) for key, diet in DIETS.items()]]


def _min_health_choices():
    return [("", "Any"), ("40", "40+"), ("70", "70+"), ("85", "85+")]


def _market_time_choices():
    return [
        ("", "Any time"),
        ("now", "Open now"),
        ("morning", "Morning"),
        ("afternoon", "Afternoon"),
        ("evening", "Evening"),
    ]


# Fixed order matters for pruning: high-selectivity filters first.
KIND_SPECS = {
    KIND_RESTAURANTS: {
        "fixed": {"types": [RESTAURANT], "source": SAVED},
        "dimensions": (
            ("area", _omit_plus_choices(AREA_CHOICES)),
            ("cuisine", _omit_plus_choices(CUISINE_CHOICES)),
            ("diet", _omit_plus_choices(_saved_diet_choices())),
            ("avoid", _omit_plus_choices(ALLERGY_CHOICES)),
            ("price", _omit_plus_choices(PRICE_CHOICES)),
            ("min_rating", _omit_plus_choices(MIN_RATING_CHOICES)),
            ("min_health", _omit_plus_choices(_min_health_choices())),
        ),
    },
    KIND_MARKETS: {
        "fixed": {"types": [FARMERS_MARKET], "source": SAVED},
        "dimensions": (
            ("area", _omit_plus_choices(AREA_CHOICES)),
            ("day", _omit_plus_choices(DAY_CHOICES)),
            ("market_time", _omit_plus_choices(_market_time_choices())),
        ),
    },
    KIND_GROCERIES: {
        "fixed": {"types": [GROCERY], "source": SAVED},
        "dimensions": (("area", _omit_plus_choices(AREA_CHOICES)),),
    },
}


@dataclass(frozen=True)
class EmptyCase:
    kind: str
    params: dict
    label: str


@dataclass(frozen=True)
class AuditResult:
    checked: int
    empties: tuple


def format_params(params):
    """Stable querystring-like label for a param dict."""
    items = []
    for key in sorted(params):
        value = params[key]
        if value in ("", None, [], ()):
            continue
        if isinstance(value, (list, tuple)):
            for item in value:
                items.append((key, item))
        else:
            items.append((key, value))
    return urlencode(items)


def apply_dimension(base, name, value):
    """Return a new params dict with one dimension set (or omitted when empty)."""
    params = {
        key: (list(val) if isinstance(val, (list, tuple)) else val)
        for key, val in base.items()
    }
    if value == "" or value is None:
        params.pop(name, None)
        return params
    if name in MULTI_FIELDS:
        params[name] = [value]
    else:
        params[name] = value
    return params


def dimension_values(kind):
    """Return (fixed_params, dimensions) for a kind.

    ``dimensions`` is a tuple of ``(name, values)`` pairs.
    """
    if kind not in KIND_SPECS:
        raise ValueError(f"Unknown kind {kind!r}; choose from {ALL_KINDS}")
    spec = KIND_SPECS[kind]
    return dict(spec["fixed"]), tuple(spec["dimensions"])


def iter_filter_cases(kind):
    """Yield every single-value combination for ``kind`` (no pruning, no DB).

    Useful for inspecting the matrix; the audit walker prunes against the DB.
    """
    fixed, dimensions = dimension_values(kind)

    def recurse(index, current):
        if index >= len(dimensions):
            yield dict(current)
            return
        name, values = dimensions[index]
        for value in values:
            yield from recurse(index + 1, apply_dimension(current, name, value))

    yield from recurse(0, fixed)


def count_matches(params):
    """How many Find-food hits ``params`` would return (saved data only)."""
    form = FindFoodForm(params)
    if not form.is_valid():
        raise ValueError(
            f"Invalid filter params {format_params(params)}: {form.errors}"
        )
    data = form.cleaned_data
    if data.get("source") == GOOGLE:
        raise ValueError("Google Places source is not supported by the filter audit")

    total = 0
    types = data["types"]
    if FARMERS_MARKET in types:
        total += len(farmers_market_items(data))
    if GROCERY in types:
        total += len(grocery_items(data))
    if RESTAURANT in types:
        total += restaurant_rows(data).count()
    return total


def audit_empty_combinations(kinds=None, progress=None):
    """Walk single-value combos with pruning; return empties (never raises on empty).

    If a partial combination already has zero matches, it is recorded and deeper
    dimensions under that prefix are skipped.
    """
    selected = tuple(kinds) if kinds else ALL_KINDS
    empties = []
    checked = 0

    for kind in selected:
        fixed, dimensions = dimension_values(kind)

        def recurse(index, current):
            nonlocal checked
            name, values = dimensions[index]
            for value in values:
                params = apply_dimension(current, name, value)
                checked += 1
                if progress:
                    progress(checked, kind, params)
                if count_matches(params) == 0:
                    empties.append(
                        EmptyCase(kind=kind, params=params, label=format_params(params))
                    )
                    continue
                if index + 1 < len(dimensions):
                    recurse(index + 1, params)

        recurse(0, fixed)

    return AuditResult(checked=checked, empties=tuple(empties))
