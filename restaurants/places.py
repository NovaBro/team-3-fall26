"""Data access for restaurants (Google Places API, Text Search "New").

Views only call get_restaurants(). To switch to another data source, replace
the body of get_restaurants() and keep the return shape the same.

Google terms restrict caching/bulk storage of Places data, so search results
are fetched at request time and not stored. locate_place() is the exception:
callers may keep its place ID and, for up to 30 days, its coordinates.
"""

import hashlib
import math
import os
import re
import unicodedata

import requests
from django.conf import settings
from django.core.cache import cache

from restaurants.diet_filters import DIETS, risky_google_types

SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
FIELD_MASK = ",".join(
    [
        "places.id",
        "places.displayName",
        "places.formattedAddress",
        "places.location",
        "places.priceLevel",
        "places.servesVegetarianFood",
        "places.googleMapsUri",
        "places.primaryType",
        "places.types",
        "places.addressComponents",
        "places.rating",
        "places.userRatingCount",
        "places.photos",
        "places.reviews",
    ]
)
HOMEPAGE_FIELD_MASK = ",".join(
    [
        "places.displayName",
        "places.formattedAddress",
        "places.priceLevel",
        "places.addressComponents",
        "places.rating",
        "places.userRatingCount",
        "places.reviews",
        "places.photos",
    ]
)

# Display label <-> Google price level
PRICE_LEVELS = {
    "$": "PRICE_LEVEL_INEXPENSIVE",
    "$$": "PRICE_LEVEL_MODERATE",
    "$$$": "PRICE_LEVEL_EXPENSIVE",
    "$$$$": "PRICE_LEVEL_VERY_EXPENSIVE",
}
PRICE_LABELS = {level: label for label, level in PRICE_LEVELS.items()}

# Rough bounding box of the five boroughs; searches without the user's
# location are restricted to it.
NYC_BOUNDS = {
    "low": {"latitude": 40.4774, "longitude": -74.2591},
    "high": {"latitude": 40.9176, "longitude": -73.7004},
}


def outside_nyc_bounds(latitude, longitude):
    return any(
        value is not None
        and not NYC_BOUNDS["low"][axis] <= value <= NYC_BOUNDS["high"][axis]
        for axis, value in (("latitude", latitude), ("longitude", longitude))
    )


DEFAULT_BIAS_RADIUS_M = 2000.0
METERS_PER_MILE = 1609.344


class PlacesError(Exception):
    """Raised with a user-friendly message when the data source fails."""


def distance_m(lat1, lng1, lat2, lng2):
    """Great-circle distance in meters (haversine)."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _normalize(place):
    location = place.get("location", {})
    components = place.get("addressComponents", [])

    def component(kind):
        return next(
            (
                item.get("longText", "")
                for item in components
                if kind in item.get("types", [])
            ),
            "",
        )

    street = " ".join(
        part for part in (component("street_number"), component("route")) if part
    )
    if not street:
        street = place.get("formattedAddress", "").split(",", 1)[0]
    zipcode = component("postal_code")
    if not zipcode:
        match = re.search(r"\b(\d{5})(?:-\d{4})?\b", place.get("formattedAddress", ""))
        zipcode = match.group(1) if match else ""
    raw_reviews = place.get("reviews") or []
    reviews = []
    for r in raw_reviews:
        text = r.get("text")
        if isinstance(text, dict):
            text = text.get("text", "")
        author = r.get("authorAttribution") or {}
        author_name = author.get("displayName") or ""
        if isinstance(author_name, dict):
            author_name = author_name.get("text", "")
        clean_text = (text or "").strip()
        if clean_text:
            reviews.append(
                {
                    "text": clean_text,
                    "author_name": (author_name or "").strip(),
                    "rating": r.get("rating"),
                    "relative_time": r.get("relativePublishTimeDescription", "") or "",
                }
            )
    chosen_review = reviews[0] if reviews else None

    return {
        "id": place.get("id", ""),
        "name": place.get("displayName", {}).get("text", "(no name)"),
        "address": place.get("formattedAddress", ""),
        "street": street,
        "zipcode": zipcode,
        "price": PRICE_LABELS.get(place.get("priceLevel", ""), ""),
        "vegetarian": place.get("servesVegetarianFood"),  # True / False / None
        "lat": location.get("latitude"),
        "lng": location.get("longitude"),
        "maps_url": place.get("googleMapsUri", ""),
        "types": {place.get("primaryType", ""), *place.get("types", [])} - {""},
        "distance_mi": None,
        "rating": place.get("rating"),
        "rating_count": place.get("userRatingCount"),
        "photo": (place.get("photos") or [{}])[0].get("name", ""),
        "reviews": reviews,
        "review": chosen_review,
    }


def _match_value(value):
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(char for char in value if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def _match_street(value, has_number=True):
    """Street words for comparing a DOHMH street with a Google one.

    Google streets start with a house number ("1385 3rd Avenue"), which is
    dropped. DOHMH streets have no house number ("3 AVENUE"), so pass
    ``has_number=False`` to keep their leading number. Ordinals lose their
    suffix ("35th" -> "35") so "WEST 35 STREET" matches "West 35th Street".
    """
    if has_number:
        value = re.sub(r"^\s*\d+[A-Za-z]?(?:-\d+[A-Za-z]?)?\s+", "", value or "")
    aliases = {
        "avenue": "ave",
        "boulevard": "blvd",
        "drive": "dr",
        "road": "rd",
        "street": "st",
        "lane": "ln",
        "place": "pl",
        "court": "ct",
        "north": "n",
        "south": "s",
        "east": "e",
        "west": "w",
    }
    words = []
    for word in _match_value(value).split():
        word = re.sub(r"^(\d+)(?:st|nd|rd|th)$", r"\1", word)
        words.append(aliases.get(word, word))
    return " ".join(words)


_NO_MATCH = "no-match"  # cached when Google answered but nothing matched


def find_restaurant_place(name, zipcode, street, api_key=None):
    """Find one confident Google Places match for an NYC inspection record.

    Answers are cached for PLACES_CACHE_SECONDS (a match or "no match"), so
    reloading the home page does not search Google again. Failed requests are
    not cached and are tried again next time.
    """
    api_key = api_key or os.environ.get("GOOGLE_API_KEY", "")
    if not api_key or not name or not zipcode:
        return None
    seconds = getattr(settings, "PLACES_CACHE_SECONDS", 0)
    key = "place:" + hashlib.sha1(f"{name}|{zipcode}|{street}".encode()).hexdigest()
    if seconds:
        hit = cache.get(key)
        if hit is not None:
            return None if hit == _NO_MATCH else hit
    place, answered = _search_restaurant_place(name, zipcode, street, api_key)
    if seconds and answered:
        cache.set(key, place if place is not None else _NO_MATCH, seconds)
    return place


def _search_restaurant_place(name, zipcode, street, api_key):
    """(place or None, whether Google answered) for one Text Search."""
    try:
        response = requests.post(
            SEARCH_URL,
            json={
                "textQuery": f"{name} {zipcode}, New York, NY",
                "maxResultCount": 10,
                "languageCode": "en",
                "locationRestriction": {"rectangle": NYC_BOUNDS},
            },
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": api_key,
                "X-Goog-FieldMask": HOMEPAGE_FIELD_MASK,
            },
            timeout=8,
        )
    except requests.RequestException:
        return None, False
    if response.status_code != 200:
        return None, False

    target_name = _match_value(name)
    target_street = _match_street(street, has_number=False)
    try:
        candidates = [_normalize(place) for place in response.json().get("places", [])]
    except (TypeError, ValueError):
        return None, False
    candidates = [place for place in candidates if place.get("zipcode") == zipcode]
    exact = [
        place for place in candidates if _match_value(place["name"]) == target_name
    ]
    if len(exact) == 1:
        return exact[0], True
    if target_street:
        exact_street = [
            place for place in exact if _match_street(place["street"]) == target_street
        ]
        if len(exact_street) == 1:
            return exact_street[0], True

        partial_street = [
            place
            for place in candidates
            if _match_value(place["name"]) != target_name
            and (
                target_name in _match_value(place["name"])
                or _match_value(place["name"]) in target_name
            )
            and _match_street(place["street"]) == target_street
        ]
        if len(partial_street) == 1:
            return partial_street[0], True
    return None, True


LOCATE_FIELD_MASK = "places.id,places.formattedAddress,places.location"


def has_api_key():
    return bool(os.environ.get("GOOGLE_API_KEY", ""))


def locate_place(query, api_key=None):
    """Return the coordinates of the top NYC match for ``query``, or None.

    Used for dataset rows that have no latitude/longitude. Returns a dict with
    id, address, lat and lng. Raises PlacesError when Google can't be asked
    (no key, network, HTTP error) so callers can tell that apart from "no match".
    """
    api_key = api_key or os.environ.get("GOOGLE_API_KEY", "")
    if not api_key:
        raise PlacesError("GOOGLE_API_KEY is not set.")
    try:
        response = requests.post(
            SEARCH_URL,
            json={
                "textQuery": query,
                "maxResultCount": 1,
                "languageCode": "en",
                "locationRestriction": {"rectangle": NYC_BOUNDS},
            },
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": api_key,
                "X-Goog-FieldMask": LOCATE_FIELD_MASK,
            },
            timeout=8,
        )
    except requests.RequestException:
        raise PlacesError("Could not reach Google Places.")
    if response.status_code != 200:
        raise PlacesError(f"Google Places returned an error ({response.status_code}).")
    try:
        places = response.json().get("places") or []
    except (TypeError, ValueError):
        raise PlacesError("Google Places returned an unreadable response.")
    location = (places[0].get("location") or {}) if places else {}
    if location.get("latitude") is None or location.get("longitude") is None:
        return None
    return {
        "id": places[0].get("id", ""),
        "address": places[0].get("formattedAddress", ""),
        "lat": location["latitude"],
        "lng": location["longitude"],
    }


def build_request(
    area="",
    prices=(),
    diet="",
    lat=None,
    lng=None,
    radius_m=None,
    cuisine="",
    open_now=False,
    min_rating=None,
):
    """Return the JSON body for a Text Search request."""
    area = (area or "").strip()
    if area and "new york" not in area.lower() and "nyc" not in area.lower():
        area = f"{area}, New York, NY"

    google = DIETS[diet]["google"] if diet else None
    kind = google["query"] if google else "restaurants"
    cuisine = (cuisine or "").strip()
    if cuisine:
        kind = f"{cuisine} {kind}"
    if area:
        query = f"{kind} in {area}"
    elif lat is not None:
        query = kind
    else:
        query = f"{kind} in New York, NY"

    body = {"textQuery": query, "maxResultCount": 20, "languageCode": "en"}
    if open_now:
        body["openNow"] = True
    if min_rating is not None:
        body["minRating"] = float(min_rating)
    # Google allows a circle only as a bias, so with the user's location we
    # bias toward it and enforce the distance ourselves in get_restaurants().
    if lat is not None and lng is not None:
        body["locationBias"] = {
            "circle": {
                "center": {"latitude": lat, "longitude": lng},
                "radius": min(radius_m or DEFAULT_BIAS_RADIUS_M, 50000.0),
            }
        }
    else:
        body["locationRestriction"] = {"rectangle": NYC_BOUNDS}
    if prices:
        body["priceLevels"] = [PRICE_LEVELS[p] for p in prices]
    if google and google["type"]:
        body["includedType"] = google["type"]
        body["strictTypeFiltering"] = True
    return body


def get_restaurants(
    area="",
    prices=(),
    diet="",
    lat=None,
    lng=None,
    radius_m=None,
    avoid=(),
    cuisine="",
    open_now=False,
    min_rating=None,
    api_key=None,
):
    """Return a list of restaurant dicts matching every given filter.

    area:     free-text neighborhood/street, e.g. "East Village"
    prices:   any of "$", "$$", "$$$", "$$$$" (empty = any price)
    diet:     "" or a key of restaurants.diet_filters.DIETS that has a "google" entry
    lat/lng:  optional user location; results are sorted by distance
    radius_m: optional max distance from lat/lng, in meters
    avoid:    allergy keys from restaurants.diet_filters, e.g. ["nuts"]
    """
    api_key = api_key or os.environ.get("GOOGLE_API_KEY", "")
    if not api_key:
        raise PlacesError("GOOGLE_API_KEY is not set. Add it to your .env file.")

    body = build_request(
        area,
        prices,
        diet,
        lat,
        lng,
        radius_m,
        cuisine=cuisine,
        open_now=open_now,
        min_rating=min_rating,
    )
    try:
        resp = requests.post(
            SEARCH_URL,
            json=body,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": api_key,
                "X-Goog-FieldMask": FIELD_MASK,
            },
            timeout=10,
        )
    except requests.RequestException:
        raise PlacesError("Could not reach Google Places. Try again in a moment.")

    if resp.status_code != 200:
        raise PlacesError(
            f"Google Places returned an error ({resp.status_code}). "
            "Check the API key, billing, and that Places API (New) is enabled."
        )

    places = [_normalize(p) for p in resp.json().get("places", [])]

    # Google already applies these, but check again so the results never
    # include a restaurant that doesn't match the selected filters.
    if prices:
        places = [p for p in places if p["price"] in prices]
    if diet == "vegetarian":
        places = [p for p in places if p["vegetarian"] is True]
    # Text Search can't exclude place types, so allergy filters run here.
    if avoid:
        risky = risky_google_types(avoid)
        places = [p for p in places if not p["types"] & risky]

    if lat is not None and lng is not None:
        for p in places:
            if p["lat"] is not None and p["lng"] is not None:
                p["distance_mi"] = (
                    distance_m(lat, lng, p["lat"], p["lng"]) / METERS_PER_MILE
                )
        if radius_m:
            limit_mi = radius_m / METERS_PER_MILE
            places = [
                p
                for p in places
                if p["distance_mi"] is not None and p["distance_mi"] <= limit_mi
            ]
        places.sort(key=lambda p: (p["distance_mi"] is None, p["distance_mi"] or 0))

    return places


# --- pin popup: one photo for a place (Google Places Photos, New) ---
_PHOTO_NAME = re.compile(r"^places/[A-Za-z0-9_-]+/photos/[A-Za-z0-9_-]+$")


# Google answers these when a photo reference has expired or is unknown.
PHOTO_GONE_STATUSES = {400, 404}


def get_photo_url(name, api_key=None, max_width=400, on_gone=None):
    """Return a plain image URL for a Google photo name, or "" if unavailable.

    The API key stays on the server: Google returns a key-free image URL.
    ``on_gone(name)`` is called when Google says the reference is no longer
    valid (photo references expire), so the caller can drop its stored copy.
    """
    api_key = api_key or os.environ.get("GOOGLE_API_KEY", "")
    if not api_key or not _PHOTO_NAME.match(name or ""):
        return ""
    try:
        resp = requests.get(
            f"https://places.googleapis.com/v1/{name}/media",
            params={"maxWidthPx": max_width, "skipHttpRedirect": "true"},
            headers={"X-Goog-Api-Key": api_key},
            timeout=10,
        )
    except requests.RequestException:
        return ""
    if resp.status_code != 200:
        if on_gone is not None and resp.status_code in PHOTO_GONE_STATUSES:
            on_gone(name)
        return ""
    return resp.json().get("photoUri", "")
