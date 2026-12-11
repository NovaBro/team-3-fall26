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
# Default direction when the user picks a sort field (or omits dir).
SORT_DEFAULT_DIR = {
    SORT_DISTANCE: DIR_ASC,
    SORT_HEALTH: DIR_DESC,
    SORT_RATING: DIR_DESC,
    SORT_PRICE: DIR_ASC,
}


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
    zip = forms.RegexField(
        required=False,
        regex=r"^\d{1,5}$",
        widget=forms.TextInput(
            attrs={"placeholder": "e.g. 11201", "inputmode": "numeric", "maxlength": 5}
        ),
        error_messages={"invalid": "Enter up to 5 digits for the ZIP code."},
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

    def clean(self):
        # ZIP doubles as a from-here origin when GPS is not set, so walking
        # distance and Distance sort work without "Use my location".
        location_from_zip = False
        zipcode = self.cleaned_data.get("zip") or ""
        if self.cleaned_data.get("lat") is None and zipcode:
            from search.find_food import origin_for_zip

            origin = origin_for_zip(zipcode)
            if origin:
                self.cleaned_data["lat"], self.cleaned_data["lng"] = origin
                location_from_zip = True
        data = super().clean()
        data["types"] = data.get("types") or [
            value for value, _label in STORE_TYPE_CHOICES
        ]
        data["source"] = data.get("source") or SAVED
        data["location_from_zip"] = bool(
            location_from_zip and data.get("lat") is not None
        )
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
