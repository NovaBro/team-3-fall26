"""Results for the Find food page: farmers markets, grocery stores and
restaurants as one list of "items" that the template and the map share.

Every item is a dict with the same keys (see ``_item``). ``kind`` and ``key``
are the community pin identity, so reviews, ratings and photos keep working.
"""

import re

from django.db.models import Avg, Max, Q
from django.urls import reverse
from urllib.parse import urlencode

from community.keys import (
    FARMERS_MARKET,
    GOOGLE,
    GROCERY,
    farmers_market_key,
    google_key,
    grocery_key,
)
from community.models import PRICE_LEVEL_LABELS, Restaurant
from restaurants.boroughs import ZIP_BOROUGHS, zip_from_address
from restaurants.diet_filters import risky_cuisines
from restaurants.places import (
    METERS_PER_MILE,
    PRICE_LEVELS,
    distance_m,
    get_restaurants,
)
from search.forms import (
    DIR_DESC,
    MARKET_DAYS,
    SORT_DISTANCE,
    SORT_HEALTH,
    SORT_PRICE,
    SORT_RATING,
)
from search.models import FarmersMarket, HealthyStore

HEALTH_THRESHOLDS = (40, 70, 85)
# "$" < "$$" < … ; unknown / blank prices sort last.
_PRICE_RANK = {"Free": 0, "$": 1, "$$": 2, "$$$": 3, "$$$$": 4}
# Approximate centers for NYC ZIP3 prefixes when the DB has no matching pins.
ZIP3_CENTERS = {
    "100": (40.7580, -73.9855),  # Midtown Manhattan
    "101": (40.7540, -73.9760),
    "102": (40.7128, -74.0130),  # Lower Manhattan
    "103": (40.5795, -74.1502),  # Staten Island
    "104": (40.8448, -73.8648),  # Bronx
    "110": (40.7223, -73.7070),  # Queens / Nassau edge
    "111": (40.7440, -73.9490),  # Long Island City
    "112": (40.6782, -73.9442),  # Brooklyn
    "113": (40.7420, -73.8250),  # Queens
    "114": (40.7020, -73.8210),
    "116": (40.5890, -73.8010),  # Rockaways
}


def origin_for_zip(zipcode):
    """Lat/lng for a ZIP used as a “from here” point.

    Prefers the average of saved places that match the ZIP prefix; falls back
    to a borough-area ZIP3 center. Returns ``None`` when the ZIP is not NYC.
    """
    zipcode = (zipcode or "").strip()
    if not zipcode.isdigit() or len(zipcode) < 3:
        return None

    restaurants = (
        Restaurant.pool.exclude(latitude=None)
        .exclude(longitude=None)
        .filter(zipcode__startswith=zipcode)
    )
    row = restaurants.aggregate(lat=Avg("latitude"), lng=Avg("longitude"))
    if row["lat"] is not None and row["lng"] is not None:
        return float(row["lat"]), float(row["lng"])

    stores = (
        HealthyStore.pool.exclude(latitude=None)
        .exclude(longitude=None)
        .filter(zip_code__startswith=zipcode)
    )
    row = stores.aggregate(lat=Avg("latitude"), lng=Avg("longitude"))
    if row["lat"] is not None and row["lng"] is not None:
        return float(row["lat"]), float(row["lng"])

    return ZIP3_CENTERS.get(zipcode[:3])


def available_health_thresholds(selected=""):
    """Health-score filter options that can match at least one restaurant.

    The highest AI score in the pool can sit below the top option (#206), so a
    threshold above it would always show "No results". A threshold that is
    already selected (an old link) stays listed so the page can show it.
    """
    from community.models import HealthScore

    top = HealthScore.objects.aggregate(top=Max("score"))["top"] or 0
    return [
        value
        for value in HEALTH_THRESHOLDS
        if value / 100 <= top or str(value) == str(selected)
    ]


def available_diets(cuisine=None, selected=""):
    """Diet keys that match at least one saved restaurant for the cuisine filter.

    ``cuisine`` is a cuisine name, a list of names, or empty (no cuisine filter).
    A diet that is already selected stays listed so an old link remains usable.
    """
    from restaurants.diet_filters import DIETS
    from search.diet_classify import diet_q

    qs = Restaurant.pool.exclude(name="").filter(
        business_status__in=(Restaurant.OPERATIONAL, "")
    )
    wanted = []
    if cuisine:
        wanted = cuisine if isinstance(cuisine, (list, tuple)) else [cuisine]
        wanted = [name for name in wanted if name]
    if wanted:
        any_of = Q()
        for name in wanted:
            any_of |= Q(cuisine__istartswith=name)
        qs = qs.filter(any_of)

    available = []
    for key in DIETS:
        if qs.filter(diet_q(key)).exists() or key == selected:
            available.append(key)
    return available


NYC_LATITUDE_RANGE = (40.3, 41.1)
NYC_LONGITUDE_RANGE = (-74.3, -73.6)
FARMERS_MARKET_LOCATION_OVERRIDES = {
    "Saratoga Farm Stand": {
        "street_address": "1965 Fulton St, Brooklyn, NY 11233",
        "zip_code": "11233",
        "latitude": 40.6785,
        "longitude": -73.916194,
    },
}
# Shop Healthy lists some Manhattan stores under the borough "New York".
BOROUGH_ALIASES = {"Manhattan": ["Manhattan", "New York"]}
TYPE_LABELS = {
    FARMERS_MARKET: "Farmers market",
    GROCERY: "Grocery",
    GOOGLE: "Restaurant",
}
MARKET_DAY_PATTERN = re.compile(
    r"\b(Mondays?|Mon|Tuesdays?|Tusdays?|Tues?|Wednesdays?|Weds?|"
    r"Thursdays?|Thurs?|Fridays?|Fris?|Saturdays?|Sats?|Sundays?|Suns?)\b",
    re.IGNORECASE,
)
ZIP_PATTERN = re.compile(r"\b(\d{5})(?:-\d{4})?\b")


def in_nyc(lat, lng):
    return (
        lat is not None
        and lng is not None
        and NYC_LATITUDE_RANGE[0] <= lat <= NYC_LATITUDE_RANGE[1]
        and NYC_LONGITUDE_RANGE[0] <= lng <= NYC_LONGITUDE_RANGE[1]
    )


def _day_index(word):
    # The NYC dataset misspells one "Tuesday" as "Tusday".
    prefix = word.casefold().replace("tus", "tues")[:3]
    return next(
        (n for n, day in enumerate(MARKET_DAYS) if day.casefold().startswith(prefix)),
        None,
    )


_TIME = re.compile(r"(noon|midnight|(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s*m\b\.?)", re.I)
# "2 - 5 p.m.": the first time shares the second one's a.m./p.m.
_SHARED_MERIDIEM = re.compile(
    r"(\d{1,2}(?::\d{2})?)(\s*[-–]\s*\d{1,2}(?::\d{2})?\s*([ap])\.?\s*m\b)", re.I
)
MARKET_TIME_WINDOWS = {
    "morning": (6 * 60, 12 * 60),
    "afternoon": (12 * 60, 17 * 60),
    "evening": (17 * 60, 22 * 60),
}


def market_hours(text):
    """(open, close) in minutes after midnight from "8 a.m. - 3 p.m.", or None."""
    found = []
    text = _SHARED_MERIDIEM.sub(r"\1 \3.m.\2", text or "")
    for m in _TIME.finditer(text):
        word = (m.group(1) or "").lower()
        if word == "noon":
            found.append(12 * 60)
        elif word == "midnight":
            found.append(24 * 60)
        else:
            hour = int(m.group(2)) % 12 + (12 if m.group(4).lower() == "p" else 0)
            found.append(hour * 60 + int(m.group(3) or 0))
        if len(found) == 2:
            break
    if len(found) < 2 or found[1] <= found[0]:
        return None
    return found[0], found[1]


def market_open_in(hours_text, window, now_minutes=None):
    """True if the market's hours overlap the window ("now" uses now_minutes)."""
    span = market_hours(hours_text)
    if span is None:
        return False
    if window == "now":
        return now_minutes is not None and span[0] <= now_minutes < span[1]
    lo, hi = MARKET_TIME_WINDOWS[window]
    return span[0] < hi and span[1] > lo


def market_weekdays(days_of_operation):
    """Weekday numbers (Monday is 0) in text like "Mon-Wed, Sat"."""
    text = days_of_operation or ""
    matches = list(MARKET_DAY_PATTERN.finditer(text))
    found = set()
    for index, match in enumerate(matches):
        start = _day_index(match.group())
        if start is None:
            continue
        found.add(start)
        if index + 1 < len(matches):
            between = text[match.end() : matches[index + 1].start()]  # noqa: E203
            end = _day_index(matches[index + 1].group())
            if end is not None and re.fullmatch(r"\s*[-–]\s*", between):
                current = start
                while current != end:
                    current = (current + 1) % len(MARKET_DAYS)
                    found.add(current)
    return found


def market_operates_on_day(days_of_operation, selected_day):
    """True if text like "Mon-Wed, Sat" includes ``selected_day``."""
    return selected_day in MARKET_DAYS and (
        MARKET_DAYS.index(selected_day) in market_weekdays(days_of_operation)
    )


def _item(kind, key, name, **fields):
    item = {
        "kind": kind,
        "category": kind,
        "type_label": TYPE_LABELS[kind],
        "key": key,
        "name": name or "(no name)",
        "address": "",
        "borough": "",
        "zipcode": "",
        "lat": None,
        "lng": None,
        "location_source": None,
        "url": "",
        "external_url": False,
        "details": [],
        "price": "",
        "rating": None,
        "rating_count": None,
        "photo_url": "",
        "distance_mi": None,
        "locate_query": "",
    }
    item.update(fields)
    if in_nyc(item["lat"], item["lng"]):
        item["location_source"] = item["location_source"] or "dataset"
    else:
        item["lat"] = item["lng"] = None
    return item


def _query(*parts):
    return " ".join(str(part).strip() for part in parts if part).strip()


def _areas(data):
    """The picked areas as a list (the form may give one string or a list)."""
    value = data.get("area") or []
    return [value] if isinstance(value, str) else list(value)


def _boroughs(area):
    return BOROUGH_ALIASES.get(area, [area])


# --- Farmers markets -------------------------------------------------------


def farmers_market_items(data):
    latest_year = FarmersMarket.pool.aggregate(latest=Max("year"))["latest"]
    if latest_year is None:
        return []
    markets = FarmersMarket.pool.filter(year=latest_year).order_by(
        "market_name", "borough", "street_address"
    )
    if _areas(data):
        markets = markets.filter(
            borough__in=[b for a in _areas(data) for b in _boroughs(a)]
        )
    if data.get("q"):
        markets = markets.filter(market_name__icontains=data["q"])

    items = []
    for market in markets:
        override = FARMERS_MARKET_LOCATION_OVERRIDES.get(market.market_name, {})
        address = override.get("street_address", market.street_address)
        zip_match = ZIP_PATTERN.search(address or "")
        zipcode = override.get("zip_code") or (zip_match.group(1) if zip_match else "")
        if data.get("zip") and not (
            zipcode.startswith(data["zip"]) or data["zip"] in (address or "")
        ):
            continue
        if data.get("day") and not market_operates_on_day(
            market.days_of_operation, data["day"]
        ):
            continue
        when = data.get("market_time")
        if when == "now":
            from datetime import datetime
            from zoneinfo import ZoneInfo

            ny = datetime.now(ZoneInfo("America/New_York"))
            if not market_operates_on_day(
                market.days_of_operation, MARKET_DAYS[ny.weekday()]
            ):
                continue
            if not market_open_in(
                market.hours_of_operations, "now", ny.hour * 60 + ny.minute
            ):
                continue
        elif when and not market_open_in(market.hours_of_operations, when):
            continue
        details = [
            text
            for text in (
                market.days_of_operation,
                market.hours_of_operations,
                market.season_dates,
                "Accepts EBT" if market.accepts_ebt.casefold() == "yes" else "",
            )
            if text
        ]
        items.append(
            _item(
                FARMERS_MARKET,
                farmers_market_key(
                    market.year, market.market_name, market.street_address
                ),
                market.market_name,
                address=address or "",
                borough=market.borough,
                zipcode=zipcode,
                lat=override.get("latitude", market.latitude),
                lng=override.get("longitude", market.longitude),
                details=details,
                locate_query=_query(market.market_name, address, market.borough, "NY"),
            )
        )
    return items


# --- Grocery (Shop Healthy) ------------------------------------------------


def grocery_items(data):
    stores = HealthyStore.pool.order_by("store_name", "street_address")
    if _areas(data):
        stores = stores.filter(
            borough__in=[b for a in _areas(data) for b in _boroughs(a)]
        )
    if data.get("q"):
        stores = stores.filter(store_name__icontains=data["q"])
    if data.get("zip"):
        stores = stores.filter(zip_code__startswith=data["zip"])
    return [
        _item(
            GROCERY,
            grocery_key(store.store_name, store.street_address, store.zip_code),
            store.store_name,
            address=store.street_address,
            borough="Manhattan" if store.borough == "New York" else store.borough,
            zipcode=store.zip_code,
            lat=store.latitude,
            lng=store.longitude,
            details=(
                [f"Shop Healthy since {store.year_awarded}"]
                if store.year_awarded
                else []
            ),
            locate_query=_query(
                store.store_name, store.street_address, store.borough, "NY"
            )
            + (f" {store.zip_code}" if store.zip_code else ""),
        )
        for store in stores
    ]


# --- Restaurants saved from Google (community.Restaurant) -------------------

RESTAURANT_ROW_FIELDS = (
    "place_id",
    "name",
    "address",
    "boro",
    "zipcode",
    "cuisine",
    "latitude",
    "longitude",
    "rating",
    "rating_count",
    "price_level",
    "photo_name",
)


def _restaurant_area(area):
    """Saved restaurants in ``area``: the stored borough, else the ZIP code.

    The address is not searched for the borough name, since a street such
    as "Manhattan Ave, Brooklyn" would match the wrong borough (#203).
    """
    by_zip = Q()
    for prefixes, boro in ZIP_BOROUGHS:
        if boro.casefold() == area.casefold():
            for prefix in prefixes:
                by_zip |= Q(zipcode__startswith=prefix)
    if not by_zip:
        return Q(boro__iexact=area)
    return Q(boro__iexact=area) | (Q(boro="") & by_zip)


def restaurant_rows(data):
    """Saved restaurants matching the filters, as value dicts (name order).

    Places Google lists as closed are left out.
    """
    qs = Restaurant.pool.exclude(name="").filter(
        business_status__in=(Restaurant.OPERATIONAL, "")
    )
    if data.get("q"):
        qs = qs.filter(name__icontains=data["q"])
    if _areas(data):
        any_area = Q()
        for area in _areas(data):
            any_area |= _restaurant_area(area)
        qs = qs.filter(any_area)
    if data.get("zip"):
        qs = qs.filter(zipcode__startswith=data["zip"])
    if data.get("cuisine"):
        wanted = (
            data["cuisine"]
            if isinstance(data["cuisine"], (list, tuple))
            else [data["cuisine"]]
        )
        any_of = Q()
        for name in wanted:
            any_of |= Q(cuisine__istartswith=name)
        qs = qs.filter(any_of)
    if data.get("diet"):
        from search.diet_classify import diet_q

        qs = qs.filter(diet_q(data["diet"]))
    if data.get("avoid"):
        qs = qs.exclude(cuisine__in=risky_cuisines(data["avoid"]))
    if data.get("price"):
        qs = qs.filter(price_level__in=[PRICE_LEVELS[p] for p in data["price"]])
    if data.get("min_rating"):
        qs = qs.filter(rating__gte=float(data["min_rating"]))
    if data.get("min_health"):
        from community.models import HealthScore

        healthy = HealthScore.objects.filter(
            score__gte=int(data["min_health"]) / 100
        ).values_list("place_id", flat=True)
        qs = qs.filter(place_id__in=list(healthy))
    from community.models import HealthScore
    from django.db.models import F, OuterRef, Subquery

    qs = qs.annotate(
        _health_rank=Subquery(
            HealthScore.objects.filter(place_id=OuterRef("place_id")).values("score")[
                :1
            ]
        )
    )
    return qs.values(*RESTAURANT_ROW_FIELDS).order_by(
        F("_health_rank").desc(nulls_last=True), "name", "place_id"
    )


def restaurant_item(row):
    """A Find food item for a saved restaurant (dict from restaurant_rows)."""
    return _item(
        GOOGLE,
        google_key(row["place_id"]),
        row["name"],
        address=row.get("address") or "",
        borough=row.get("boro") or "",
        zipcode=row.get("zipcode") or "",
        lat=row.get("latitude"),
        lng=row.get("longitude"),
        location_source="google",
        place_id=row["place_id"],
        url=reverse("search:restaurant_detail", args=[row["place_id"]]),
        details=[row["cuisine"]] if row.get("cuisine") else [],
        price=PRICE_LEVEL_LABELS.get(row.get("price_level") or "", ""),
        rating=row.get("rating"),
        rating_count=row.get("rating_count"),
        photo_url=_photo_url(row.get("photo_name")),
    )


# --- Restaurants from Google Places ----------------------------------------


def _photo_url(photo):
    if not photo:
        return ""
    return reverse("restaurants:photo") + "?" + urlencode({"name": photo})


def google_restaurant_items(data, radius_m):
    """Live Google Places results (raises PlacesError), filtered like the
    saved restaurants where Google has no matching filter. Each links to its
    detail page, which stores the place the first time it is opened."""
    places = get_restaurants(
        cuisine=(
            data["cuisine"]
            if isinstance(data["cuisine"], str)
            else (list(data["cuisine"]) or [""])[0]
        ),
        area=(_areas(data) or [""])[0],
        prices=data["price"],
        diet=data["diet"],
        lat=data["lat"],
        lng=data["lng"],
        radius_m=radius_m,
        avoid=data["avoid"],
        open_now=data["open_now"],
        min_rating=float(data["min_rating"]) if data["min_rating"] else None,
    )
    items = []
    for place in places:
        zipcode = place.get("zipcode") or zip_from_address(place.get("address"))
        if data.get("q") and data["q"].casefold() not in place["name"].casefold():
            continue
        if data.get("zip") and not (zipcode or "").startswith(data["zip"]):
            continue
        details = []
        if place.get("vegetarian") is True:
            details.append("Vegetarian options")
        place_id = place.get("id") or ""
        items.append(
            _item(
                GOOGLE,
                google_key(place_id or place["name"]),
                place["name"],
                address=place.get("address", ""),
                zipcode=zipcode or "",
                lat=place.get("lat"),
                lng=place.get("lng"),
                location_source="google",
                url=(
                    reverse("search:restaurant_detail", args=[place_id])
                    if place_id
                    else place.get("maps_url", "")
                ),
                external_url=not place_id and bool(place.get("maps_url")),
                details=details,
                price=place.get("price", ""),
                rating=place.get("rating"),
                rating_count=place.get("rating_count"),
                photo_url=_photo_url(place.get("photo")),
                distance_mi=place.get("distance_mi"),
            )
        )
    return items


# --- Shared helpers --------------------------------------------------------


def set_distances(items, lat, lng):
    for item in items:
        if item["lat"] is not None and lat is not None:
            item["distance_mi"] = (
                distance_m(lat, lng, item["lat"], item["lng"]) / METERS_PER_MILE
            )


def attach_health_scores(items):
    """Set ``health`` (0–100) on restaurant items from stored MiniLM scores."""
    ids = [i["place_id"] for i in items if i.get("place_id")]
    if not ids:
        for item in items:
            item.setdefault("health", None)
        return items
    from community.models import HealthScore

    scores = dict(
        HealthScore.objects.filter(place_id__in=ids).values_list("place_id", "score")
    )
    for item in items:
        score = scores.get(item.get("place_id"))
        item["health"] = round(score * 100) if score is not None else None
    return items


def _sort_value(item, sort):
    """Return ``(has_value, value)`` for the chosen sort field."""
    if sort == SORT_DISTANCE:
        value = item.get("distance_mi")
        return value is not None, value if value is not None else 0
    if sort == SORT_HEALTH:
        value = item.get("health")
        return value is not None, value if value is not None else 0
    if sort == SORT_RATING:
        value = item.get("rating")
        return value is not None, value if value is not None else 0
    if sort == SORT_PRICE:
        label = item.get("price") or ""
        if label in _PRICE_RANK:
            return True, _PRICE_RANK[label]
        return False, 0
    return True, item.get("name") or ""


def sort_items(items, sort, direction=DIR_DESC):
    """Order Find food items; missing values always sink to the bottom."""
    reverse = direction == DIR_DESC
    present, missing = [], []
    for item in items:
        has_value, _value = _sort_value(item, sort)
        (present if has_value else missing).append(item)

    def key(item):
        _has, value = _sort_value(item, sort)
        return (value, (item.get("name") or "").casefold(), item.get("key") or "")

    present.sort(key=key, reverse=reverse)
    missing.sort(
        key=lambda item: ((item.get("name") or "").casefold(), item.get("key") or "")
    )
    return present + missing


def near(items, lat, lng, radius_m):
    """Items with distances set, inside ``radius_m`` if given, nearest first."""
    if lat is None:
        return items
    set_distances(items, lat, lng)
    if radius_m:
        limit = radius_m / METERS_PER_MILE
        items = [
            item
            for item in items
            if item["distance_mi"] is not None and item["distance_mi"] <= limit
        ]
    return sorted(
        items, key=lambda item: (item["distance_mi"] is None, item["distance_mi"] or 0)
    )


def map_point(item):
    return {
        "name": item["name"],
        "lat": item["lat"],
        "lng": item["lng"],
        "category": item["category"],
        "kind": item["kind"],
        "key": item["key"],
        "address": item["address"],
        "url": item["url"],
    }


class Chain:
    """Several sequences read as one, so a Paginator can page across them.

    Each segment is ``(sequence, transform)``; querysets are counted with
    ``.count()`` and only the requested slice is fetched.
    """

    def __init__(self, *segments):
        self.segments = segments
        self._lengths = None

    def lengths(self):
        if self._lengths is None:
            self._lengths = [
                seq.count() if hasattr(seq, "query") else len(seq)
                for seq, _transform in self.segments
            ]
        return self._lengths

    def __len__(self):
        return sum(self.lengths())

    def __getitem__(self, index):
        if not isinstance(index, slice):
            return self[index : index + 1][0]  # noqa: E203
        start, stop, _step = index.indices(len(self))
        out, offset = [], 0
        for (seq, transform), length in zip(self.segments, self.lengths()):
            lo, hi = max(start - offset, 0), min(stop - offset, length)
            if lo < hi:
                out.extend(transform(row) for row in seq[lo:hi])
            offset += length
        return out
