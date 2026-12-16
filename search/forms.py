import hashlib

from django import forms

from restaurants.diet_filters import DIETS
from restaurants.forms import AREA_CHOICES, CUISINE_CHOICES, RestaurantFilterForm

FARMERS_MARKET = "farmers_market"
GROCERY = "grocery"
RESTAURANT = "restaurant"
STORE_TYPE_CHOICES = [
    (RESTAURANT, "restaurants"),
    (FARMERS_MARKET, "markets"),
    (GROCERY, "groceries"),
]

SAVED = "saved"
GOOGLE = "google"
SOURCE_CHOICES = [
    (SAVED, "Saved NYC restaurants"),
    (GOOGLE, "Google Places (live)"),
]

MARKET_DAYS = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
]
DAY_CHOICES = [("", "Any day"), *((day, day) for day in MARKET_DAYS)]
DIET_CHOICES = [("", "Any"), *((key, diet["label"]) for key, diet in DIETS.items())]

# Filters only a live Google search can apply; ignored for saved restaurants.
GOOGLE_ONLY_FIELDS = ("open_now",)

SORT_DISTANCE = "distance"
SORT_HEALTH = "health"
SORT_RATING = "rating"
SORT_PRICE = "price"
SORT_CHOICES = [
    (SORT_DISTANCE, "Distance"),
    (SORT_HEALTH, "Health score"),
    (SORT_RATING, "Rating"),
    (SORT_PRICE, "Price"),
]
DIR_ASC = "asc"
DIR_DESC = "desc"
DIR_CHOICES = [
    (DIR_ASC, "Low to high"),
    (DIR_DESC, "High to low"),
]
# One line per option in the "Sort by" menu: (sort, dir, label).
SORT_MENU = [
    (SORT_HEALTH, DIR_DESC, "Health score: high to low"),
    (SORT_DISTANCE, DIR_ASC, "Distance: nearest first"),
    (SORT_RATING, DIR_DESC, "Rating: high to low"),
    (SORT_PRICE, DIR_ASC, "Price: low to high"),
    (SORT_PRICE, DIR_DESC, "Price: high to low"),
]
# Default direction when the user picks a sort field (or omits dir).
SORT_DEFAULT_DIR = {
    SORT_DISTANCE: DIR_ASC,
    SORT_HEALTH: DIR_DESC,
    SORT_RATING: DIR_DESC,
    SORT_PRICE: DIR_ASC,
}


PLACE_CACHE_SECONDS = 60 * 60 * 24 * 30


def origin_for_place(text):
    """(lat, lng) for a place, address, neighborhood or ZIP in NYC.

    Returns ``(origin, None)`` or ``(None, error message)``. Digits are read
    as a ZIP code; anything else is looked up once with Google and cached.
    """
    from django.core.cache import cache

    from restaurants.places import PlacesError, locate_place
    from search.find_food import in_nyc, origin_for_zip
    from search.nyc_places import place_origin

    text = " ".join((text or "").split())
    if text.isdigit():
        origin = origin_for_zip(text)
        if origin:
            return origin, None
        return None, "We couldn't find that ZIP code in New York City."
    listed = place_origin(text)
    if listed:
        return listed, None
    key = "place-origin:" + hashlib.sha1(text.casefold().encode()).hexdigest()
    cached = cache.get(key)
    if cached is not None:
        origin = tuple(cached) if cached else None
    else:
        try:
            match = locate_place(text)
        except PlacesError:
            return None, "Place search isn't available right now. Try a ZIP code."
        origin = (match["lat"], match["lng"]) if match else None
        # The search box covers a rectangle around the city; keep NYC only.
        if origin and (not in_nyc(*origin) or ", NJ" in (match.get("address") or "")):
            origin = None
        cache.set(key, list(origin) if origin else [], PLACE_CACHE_SECONDS)
    if origin:
        return origin, None
    return None, "We couldn't find that place in New York City."


class FindFoodForm(RestaurantFilterForm):
    """Every filter from the old Restaurants and Find restaurants tabs, plus
    store types and a farmers market day."""

    types = forms.MultipleChoiceField(
        required=False,
        choices=STORE_TYPE_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        error_messages={"invalid_choice": "%(value)s is not a valid store type."},
    )
    q = forms.CharField(
        required=False,
        max_length=100,
        strip=True,
        widget=forms.TextInput(attrs={"placeholder": "Search a place"}),
    )
    # Location: a place, an address, a neighborhood or a ZIP code (still
    # sent as ``zip`` so old links keep working).
    zip = forms.CharField(
        required=False,
        max_length=120,
        strip=True,
        widget=forms.TextInput(
            attrs={
                "placeholder": "Place or ZIP code",
                "autocomplete": "off",
                "aria-label": "Place or ZIP code",
            }
        ),
    )
    source = forms.ChoiceField(
        required=False,
        choices=SOURCE_CHOICES,
        widget=forms.RadioSelect,
        error_messages={"invalid_choice": "Choose where restaurant results come from."},
    )
    day = forms.ChoiceField(
        required=False,
        choices=DAY_CHOICES,
        error_messages={"invalid_choice": "%(value)s is not a day of the week."},
    )
    # 168: several areas at once on the Search page.
    area = forms.MultipleChoiceField(
        required=False,
        choices=[c for c in AREA_CHOICES if c[0]],
        widget=forms.CheckboxSelectMultiple,
        error_messages={
            "invalid_choice": (
                "%(value)s is not a valid borough. Choose one from the list."
            )
        },
    )
    # 100: several cuisines at once on the Search page.
    cuisine = forms.MultipleChoiceField(
        required=False,
        choices=[c for c in CUISINE_CHOICES if c[0]],
        widget=forms.CheckboxSelectMultiple,
        error_messages={"invalid_choice": "Choose a cuisine from the list."},
    )
    market_time = forms.ChoiceField(
        required=False,
        choices=[
            ("", "Any time"),
            ("now", "Open now"),
            ("morning", "Morning"),
            ("afternoon", "Afternoon"),
            ("evening", "Evening"),
        ],
        error_messages={"invalid_choice": "Choose a time from the list."},
    )
    min_health = forms.ChoiceField(
        required=False,
        choices=[("", "Any"), ("40", "40+"), ("70", "70+"), ("85", "85+")],
        error_messages={"invalid_choice": "Choose a health score from the list."},
    )
    sort = forms.ChoiceField(
        required=False,
        choices=SORT_CHOICES,
        error_messages={"invalid_choice": "Choose a sort option from the list."},
    )
    dir = forms.ChoiceField(
        required=False,
        choices=DIR_CHOICES,
        error_messages={"invalid_choice": "Choose ascending or descending."},
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Saved restaurants filter by their Gemini diet label (every diet), live
        # Google results by place type (all but kosher); offer them all.
        self.fields["diet"].choices = DIET_CHOICES
        # Walking time as pill buttons in the Location chip.
        self.fields["distance"].widget = forms.RadioSelect(
            choices=self.fields["distance"].choices
        )

    def clean(self):
        # The place or ZIP doubles as a from-here origin when GPS is not set,
        # so walking distance and Distance sort work without "Use my location".
        location_from_zip = False
        place = self.cleaned_data.get("zip") or ""
        if self.cleaned_data.get("lat") is None and place:
            origin, error = origin_for_place(place)
            if origin:
                self.cleaned_data["lat"], self.cleaned_data["lng"] = origin
                location_from_zip = True
            else:
                self.add_error("zip", error)
        data = super().clean()
        data["types"] = data.get("types") or [
            value for value, _label in STORE_TYPE_CHOICES
        ]
        data["source"] = data.get("source") or SAVED
        data["location_from_zip"] = bool(
            location_from_zip and data.get("lat") is not None
        )
        place = " ".join((data.get("zip") or "").split())
        data["location_label"] = ""
        if data["location_from_zip"]:
            data["location_label"] = (
                f"ZIP {place}" if place.isdigit() else f"Near {place}"
            )
        # The place is the starting point; the walking distance (or Distance
        # sort) does the filtering. A bare ZIP with no distance still filters
        # by ZIP code, as before.
        if data.get("zip") and (not place.isdigit() or data.get("distance")):
            data["zip"] = ""
        if "zip" in self.errors:
            # One message is enough: the place itself wasn't found.
            self.errors.pop("distance", None)
        if data["source"] == SAVED:
            for name in GOOGLE_ONLY_FIELDS:
                data[name] = self.fields[name].to_python(None)
        diet = data.get("diet")
        if diet and RESTAURANT in data["types"]:
            if data["source"] == GOOGLE and not DIETS[diet]["google"]:
                self.add_error(
                    "diet",
                    f"{DIETS[diet]['label']} is only available with saved "
                    "restaurants.",
                )
        sort = data.get("sort") or (
            SORT_DISTANCE if data.get("lat") is not None else SORT_HEALTH
        )
        if sort == SORT_DISTANCE and data.get("lat") is None:
            sort = SORT_HEALTH
        data["sort"] = sort
        data["dir"] = data.get("dir") or SORT_DEFAULT_DIR[sort]
        return data

    @property
    def google_only_filters_ignored(self):
        """True when live-only filters were sent but saved restaurants are used."""
        if self.cleaned_data.get("source") != SAVED:
            return False
        return any(self.data.get(name) for name in GOOGLE_ONLY_FIELDS)
