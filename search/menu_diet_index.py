"""Cached index: which pool restaurants have a stored dish for each diet.

Search uses this so diet filters mean "has a matching menu item" (MenuStat or
MenuEstimate). Built with ``dish_supports_diet`` (strict cues).
"""

from __future__ import annotations

from django.core.cache import cache

from restaurants.diet_filters import DIETS
from search.dish_diets import dish_supports_diet

CACHE_VERSION = "v1"
CACHE_TTL = 60 * 60  # one hour
_DIET_KEY = "menu_diet_ids:{ver}:{diet}"
_ANY_MENU_KEY = "menu_diet_any:{ver}"


def _diet_cache_key(diet):
    return _DIET_KEY.format(ver=CACHE_VERSION, diet=diet)


def clear_menu_diet_cache():
    """Drop cached diet place-id sets (tests / after menu imports)."""
    cache.delete(_ANY_MENU_KEY.format(ver=CACHE_VERSION))
    for diet in DIETS:
        cache.delete(_diet_cache_key(diet))


def _pool_restaurants():
    from community.models import Restaurant

    return list(
        Restaurant.pool.exclude(name="")
        .filter(business_status__in=(Restaurant.OPERATIONAL, ""))
        .values_list("place_id", "name")
    )


def _estimate_menus():
    """{place_id: [item dict, ...]} for current MenuEstimate rows with items."""
    from community.models import MenuEstimate
    from search import menu_estimate as me

    out = {}
    for row in MenuEstimate.objects.iterator():
        if me.is_current(row.model_name) and row.items:
            out[row.place_id] = row.items
    return out


def _menustat_dishes(name):
    """[(item_name, description)] for a MenuStat chain match, else []."""
    from search.menustat import match_menustat_restaurant
    from search.models import MenuItem

    chain = match_menustat_restaurant(name)
    if not chain:
        return []
    return list(
        MenuItem.objects.filter(restaurant=chain).values_list(
            "item_name", "item_description"
        )[:80]
    )


def _dishes_for_place(place_id, name, estimates):
    """Iterable of (name, description, kind) for Search indexing."""
    rows = _menustat_dishes(name)
    if rows:
        for item_name, desc in rows:
            yield item_name or "", desc or "", "food"
        return
    for item in estimates.get(place_id) or ():
        kind = item.get("kind") or "main"
        # Estimate kinds: main/side/drink/dessert
        dish_kind = "drink" if kind == "drink" else "food"
        yield item.get("name") or "", item.get("description") or "", dish_kind


def _build_index():
    """Return ({diet: set(place_id)}, set(place_ids_with_any_menu))."""
    from search.menustat import clear_menustat_cache

    clear_menustat_cache()
    estimates = _estimate_menus()
    by_diet = {diet: set() for diet in DIETS}
    with_menu = set()

    for place_id, name in _pool_restaurants():
        dishes = list(_dishes_for_place(place_id, name, estimates))
        if not dishes:
            continue
        with_menu.add(place_id)
        for diet in DIETS:
            for dish_name, desc, kind in dishes:
                if dish_supports_diet(dish_name, desc, diet, kind):
                    by_diet[diet].add(place_id)
                    break
    return by_diet, with_menu


def places_with_any_menu():
    """Place ids in the pool that have MenuStat or a current MenuEstimate."""
    key = _ANY_MENU_KEY.format(ver=CACHE_VERSION)
    hit = cache.get(key)
    if hit is not None:
        return set(hit)
    by_diet, with_menu = _build_index()
    cache.set(key, list(with_menu), CACHE_TTL)
    for diet, ids in by_diet.items():
        cache.set(_diet_cache_key(diet), list(ids), CACHE_TTL)
    return with_menu


def place_ids_for_diet(diet):
    """Place ids that have at least one stored dish supporting ``diet``."""
    if diet not in DIETS:
        return set()
    key = _diet_cache_key(diet)
    hit = cache.get(key)
    if hit is not None:
        return set(hit)
    by_diet, with_menu = _build_index()
    cache.set(_ANY_MENU_KEY.format(ver=CACHE_VERSION), list(with_menu), CACHE_TTL)
    for d, ids in by_diet.items():
        cache.set(_diet_cache_key(d), list(ids), CACHE_TTL)
    return set(by_diet.get(diet) or ())
