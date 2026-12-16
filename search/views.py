import hashlib
import logging
import math
from collections import Counter
from datetime import datetime
from urllib.parse import urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.core.paginator import Paginator
from django.db.models import (
    Avg,
    BigIntegerField,
    Case,
    Count,
    F,
    IntegerField,
    Q,
    Value,
    When,
    Window,
)
from django.db.models.functions import Coalesce, Lower, Mod, NullIf, RowNumber, Trim
from django.http import Http404, HttpResponseBadRequest, JsonResponse, QueryDict
from django.shortcuts import redirect, render
from django.utils.dateparse import parse_time
from django.utils.http import url_has_allowed_host_and_scheme
from django.urls import reverse
from django.views.decorators.vary import vary_on_headers
from django.views.decorators.http import require_GET, require_POST

from accounts.checkin import DEFAULT_HEADLINE, picker_context, todays_log
from assistant.recommend import personalized_picks
from community.keys import GOOGLE as GOOGLE_KIND, google_key
from community.models import (
    HealthScore,
    PRICE_LEVEL_LABELS,
    CommunitySubject,
    PlaceEnrichment,
    PlaceReview,
    ReasonBlurb,
    RecommendationFeedback,
    Restaurant,
    UserRating,
)
from restaurants.diet_filters import ALLERGY_CHOICES, HOMEPAGE_DIET_CHOICES
from restaurants.places import PlacesError, distance_m, locate_place, outside_nyc_bounds
from search import (
    ai_scores,
    diet_classify,
    find_food,
    menu_estimate,
    reason_writer,
    what_to_order,
)
from search.dish_diets import diets_for_text
from search.cook_at_home import (
    cook_at_home_picks,
    find_food_cook_url,
    is_cook_at_home_check_in,
)
from search.user_location import (
    clear_user_latlng,
    map_bootstrap,
    parse_latlng,
    save_user_latlng,
    user_latlng,
)
from search.forms import (
    FARMERS_MARKET,
    GOOGLE,
    GROCERY,
    RESTAURANT,
    SAVED,
    SORT_DEFAULT_DIR,
    SORT_HEALTH,
    STORE_TYPE_CHOICES,
    FindFoodForm,
)
from search.goal_fit import menu_nutrients
from search.locations import resolve
from search.menustat import (
    menu_nutrition_for_name,
    top_low_calorie_meals,
)
from accounts.mood import today_ny
from search.recommend import (
    COMFORT_MOOD_CUISINES,
    FAST_FOOD_PREFIXES,
    HEALTHY_CUISINES,
    HEARTY_ENERGY_CUISINES,
    LIGHT_ENERGY_CUISINES,
    NON_MEAL_CUISINES,
    NON_MEAL_PREFIXES,
    UNHEALTHY_CUISINES,
    bmi_weight_loss,
    build_feedback_prefs,
    daily_seed,
    home_zip_boro,
    mood_overlay,
    pick_display_review,
    pick_top,
    score_restaurant,
)
from search.profile_options import (
    name_regex,
    normalize_goals,
    parse_allergies,
    parse_foods,
    strong_allergy_cuisines,
)
from search.services.places import PlacesAPIError, enrich_place_id, ensure_photos

PAGE_SIZE = 25
# Top picks candidates: the first POOL_SIZE places for a meal in the viewer's
# own ranking (the same list Explore more pages through), one Google lookup
# each. Explore more's first page is drawn from the same places, so its
# lookups come from the cache.
POOL_SIZE = 25
PICKS_TIME_ZONE = ZoneInfo("America/New_York")
MAX_CANDIDATES = 31  # POOL_SIZE + favorite and nearby extras
FAVORITE_EXTRA = 3
NEARBY_EXTRA = 3
# Extra meal places matched to today's mood/energy so scoring can
# actually flip Top 3 (the default pool is already "healthy" and too uniform).
MOOD_POOL_EXTRA = 8
# Enriched Top Picks candidates (base_score, no mood) for cheap rerank after check-in.
TOP_PICKS_POOL_CACHE_PREFIX = "top_picks_pool:"
TOP_PICKS_POOL_CACHE_TTL = 60 * 60 * 24  # seconds


def _top_picks_pool_cache_key(user_id, boro, seed):
    day = today_ny().isoformat()
    return f"{TOP_PICKS_POOL_CACHE_PREFIX}{user_id or 'anon'}:{day}:{boro}:{seed}"


def _store_top_picks_pool(user_id, boro, seed, picks):
    """Cache enriched candidates so mood changes can rerank without Google I/O."""
    key = _top_picks_pool_cache_key(user_id, boro, seed)
    cache.set(key, picks, TOP_PICKS_POOL_CACHE_TTL)
    return key


def _load_top_picks_pool(user_id, boro, seed):
    return cache.get(_top_picks_pool_cache_key(user_id, boro, seed))


def _sort_menu(current_sort, current_dir):
    """Options for the Search "Sort by" menu, with the chosen one marked."""
    from search.forms import SORT_MENU

    menu = [
        {
            "sort": sort,
            "dir": direction,
            "label": label,
            "on": sort == current_sort and direction == current_dir,
        }
        for sort, direction, label in SORT_MENU
    ]
    chosen = next((item for item in menu if item["on"]), None)
    if chosen is None:
        # e.g. distance far-first from an old link: name the field only.
        chosen = next((item for item in menu if item["sort"] == current_sort), menu[0])
    return {"items": menu, "label": chosen["label"]}


def index(request):
    """Find food: farmers markets, grocery stores and restaurants on one map."""
    data = request.GET.copy()
    if not data.getlist("types"):
        data.setlist("types", [value for value, _label in STORE_TYPE_CHOICES])
    if not data.get("source"):
        data["source"] = SAVED
    form = FindFoodForm(data)
    context = {
        "form": form,
        "page_obj": None,
        "items": [],
        "map_points": [],
        "result_points": [],
        "counts": {},
        "login_url": reverse("accounts:login"),
        "error": "",
        "notes": [],
        "location": None,
        "store_types": STORE_TYPE_CHOICES,
        "diet_pills": HOMEPAGE_DIET_CHOICES,
        "available_diet_keys": find_food.available_diets(
            data.getlist("cuisine"), data.get("diet", "")
        ),
        "health_thresholds": find_food.available_health_thresholds(
            data.get("min_health", "")
        ),
        "home_back_url": _search_home_back_url(request.GET),
        "sort_default_dirs": SORT_DEFAULT_DIR,
        "current_sort": data.get("sort")
        or ("distance" if data.get("lat") or data.get("zip") else "health"),
        "current_dir": data.get("dir")
        or SORT_DEFAULT_DIR.get(
            data.get("sort")
            or ("distance" if data.get("lat") or data.get("zip") else "health"),
            "desc",
        ),
        "location_from_zip": False,
        "location_label": "",
    }
    if form.is_valid():
        context.update(_find_food(form, request))
        context["current_sort"] = form.cleaned_data["sort"]
        context["current_dir"] = form.cleaned_data["dir"]
        context["location_from_zip"] = form.cleaned_data.get("location_from_zip", False)
        context["location_label"] = form.cleaned_data.get("location_label", "")
        context["sort_menu"] = _sort_menu(
            context["current_sort"], context["current_dir"]
        )
        # 89: liked = favorite heart on the list rows.
        if request.user.is_authenticated:
            _liked = set(
                RecommendationFeedback.objects.filter(
                    user_id=request.user.pk, value=RecommendationFeedback.LIKE
                ).values_list("place_id", flat=True)
            )
            for _i in context.get("items", []):
                _i["liked"] = _i.get("place_id") in _liked
    return render(request, "search/index.html", context)


def _find_food(form, request=None):
    data = form.cleaned_data
    lat, lng, radius_m = data["lat"], data["lng"], form.radius_m
    types = data["types"]
    google = data["source"] == GOOGLE
    notes, error = [], ""

    markets = find_food.farmers_market_items(data) if FARMERS_MARKET in types else []
    stores = find_food.grocery_items(data) if GROCERY in types else []
    # Stored coordinates only here; Google is asked for the visible page below.
    resolve(markets + stores, fetch=False)
    markets = find_food.near(markets, lat, lng, radius_m)
    stores = find_food.near(stores, lat, lng, radius_m)

    restaurants = []
    if RESTAURANT in types:
        if google:
            try:
                restaurants = find_food.google_restaurant_items(data, radius_m)
            except PlacesError as exc:
                error = str(exc)
        else:
            restaurants = [
                find_food.restaurant_item(row)
                for row in find_food.restaurant_rows(data)
            ]
            if lat is not None:
                restaurants = find_food.near(restaurants, lat, lng, radius_m)
    if form.google_only_filters_ignored:
        notes.append("The open-now filter only applies to live Google results.")

    combined = restaurants + markets + stores
    find_food.set_distances(combined, lat, lng)
    # MiniLM for min_health / non-health sorts; Health+ sort uses composite below.
    find_food.attach_health_scores(combined)
    # Sort by the same composite Health+ the list shows (not raw MiniLM).
    if request is not None and data["sort"] == SORT_HEALTH:
        _attach_viewer_health_scores(request, combined)
    combined = find_food.sort_items(combined, data["sort"], data["dir"])

    page_obj = Paginator(combined, PAGE_SIZE).get_page(form.data.get("page"))
    items = list(page_obj.object_list)
    resolve(items, fetch=True)
    # Same composite Health+ as the detail page and place panel (list mismatch).
    if request is not None:
        if data["sort"] != SORT_HEALTH:
            _attach_viewer_health_scores(request, items)
        # When sort=health, items already carry composite scores from above.
    # 72: goal tags (same names and bars as Top picks; stored scores only).
    ids = [i["place_id"] for i in items if i.get("place_id")]
    if ids:
        from search.recommend import GOAL_TAG_MIN, GOAL_TAG_MIN_BY_GOAL, GOAL_TAGS

        goal_rows = dict(
            HealthScore.objects.filter(
                place_id__in=ids, goal_scores__isnull=False
            ).values_list("place_id", "goal_scores")
        )
        for i in items:
            goals = goal_rows.get(i.get("place_id")) or {}
            fits = sorted(
                (
                    (v, GOAL_TAGS[k])
                    for k, v in goals.items()
                    if k in GOAL_TAGS and v >= GOAL_TAG_MIN_BY_GOAL.get(k, GOAL_TAG_MIN)
                ),
                reverse=True,
            )
            i["tags"] = [label for _v, label in fits[:2]]

    on_map = {}
    for item in combined:
        if item["lat"] is not None:
            on_map.setdefault(item["key"], find_food.map_point(item))

    return {
        "page_obj": page_obj,
        "items": items,
        "map_points": list(on_map.values()),
        "result_points": [find_food.map_point(item) for item in items],
        "counts": {
            RESTAURANT: len(restaurants) if RESTAURANT in types else None,
            FARMERS_MARKET: len(markets) if FARMERS_MARKET in types else None,
            GROCERY: len(stores) if GROCERY in types else None,
        },
        "total": page_obj.paginator.count,
        "error": error,
        "notes": notes,
        "location": {"lat": lat, "lng": lng} if lat is not None else None,
        "location_from_zip": bool(data.get("location_from_zip")),
        "avoiding_allergens": bool(data["avoid"]) and RESTAURANT in types,
        "allergy_options": ALLERGY_CHOICES,
    }


def _redirect_to_index(request, **defaults):
    """Old tabs now live on the Find food page; keep their links working."""
    query = request.GET.copy() if request.GET else QueryDict(mutable=True)
    for name, value in defaults.items():
        if name not in query:
            query.setlist(name, value if isinstance(value, list) else [value])
    url = reverse("search:index")
    return redirect(f"{url}?{query.urlencode()}" if query else url, permanent=False)


def find_restaurants_redirect(request):
    # A submitted Find restaurants search was a live Google search.
    defaults = {"types": [RESTAURANT], "source": GOOGLE} if request.GET else {}
    return _redirect_to_index(request, **defaults)


def farmers_markets_redirect(request):
    return _redirect_to_index(request, types=[FARMERS_MARKET])


def combined_map_redirect(request):
    return _redirect_to_index(request)


def explore_redirect(request, slug=""):
    return _redirect_to_index(request)


def _photo_url_for(google_place):
    photo = (google_place or {}).get("photo")
    if photo:
        return reverse("restaurants:photo") + "?" + urlencode({"name": photo})
    return ""


def _name_starts_with(prefixes):
    """Q for an annotated ``name`` that starts with any brand in *prefixes*."""
    query = Q()
    for prefix in prefixes:
        query |= (
            Q(name__iexact=prefix)
            | Q(name__istartswith=prefix + " ")
            | Q(name__istartswith=prefix + "#")
        )
    return query


def _mood_check_in_for(request):
    """Today's NY mood/energy log for the signed-in user, else None."""
    return todays_log(request.user)


def _checkin_context(request):
    """Banner headline plus develop's mood/energy dropdowns when logged in."""
    if request.user.is_authenticated:
        return {"show_checkin": True, **picker_context(request.user)}
    title, lede = DEFAULT_HEADLINE
    return {"show_checkin": False, "hero_title": title, "hero_lede": lede}


def _profile_for(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    try:
        return user.profile
    except ObjectDoesNotExist:
        return None


def _food_q(option):
    """Rows matching a profile food choice: its cuisines or a word in the name."""
    q = Q(cuisine__in=option.cuisines) if option.cuisines else Q(place_id__in=[])
    if option.words:
        q |= Q(name__iregex=name_regex(option.words))
    return q


def _today():
    return datetime.now(PICKS_TIME_ZONE).date()


def _ai_scores(place_id, name="", reviews=()):
    """(AI health score 0–1 or None, {goal: 0-1}) for a restaurant.

    Stored scores are reused; a place without them is scored from the given
    reviews on the spot (see search/ai_scores.py)."""
    texts = [r.get("text", "") if isinstance(r, dict) else r for r in reviews or ()]
    return ai_scores.ai_scores_for(place_id, name, texts)


def _goal_nutrients(profile, name):
    """MenuStat nutrient medians for the goal fit; skipped without goals."""
    goals = normalize_goals(getattr(profile, "health_goals", None))
    if not goals and bmi_weight_loss(profile) is None:
        return None
    return menu_nutrients(name)


def _feedback_prefs(request):
    """The viewer's Like / Not interested buttons and star ratings, or None."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    explicit = list(
        RecommendationFeedback.objects.filter(user_id=user.pk).values_list(
            "place_id", "name", "cuisine", "value"
        )
    )
    stars = {
        key.removeprefix("google:"): score
        for key, score in UserRating.objects.filter(
            user_id=user.pk, subject__kind=GOOGLE_KIND
        ).values_list("subject__key", "score")
    }
    star_ratings = []
    if stars:
        rows = Restaurant.objects.filter(place_id__in=stars).values(
            "place_id", "name", "cuisine"
        )
        star_ratings = [
            (row["place_id"], row["name"], row["cuisine"], stars[row["place_id"]])
            for row in rows
        ]
    return build_feedback_prefs(explicit, star_ratings)


def _pick_feedback_values(user_id, picks):
    return dict(
        RecommendationFeedback.objects.filter(
            user_id=user_id, place_id__in=[pick["place_id"] for pick in picks]
        ).values_list("place_id", "value")
    )


# Gyms and studios with a juice bar can be listed as restaurants, but they are
# not places to eat out, so Top picks skip names with these whole words.
NOT_A_RESTAURANT_NAME = r"\b(FITNESS|GYM|YOGA|PILATES)\b"


def _mood_boost_cuisines(mood_check_in):
    """Cuisines to force into the Top Picks pool for today's check-in.

    Aligns with scoring policy 2H: high mood+energy needs light/healthy variety
    in the pool; low needs comfort/hearty so laxer deltas can change Top 3.
    """
    from search.recommend import check_in_strictness, STRICTNESS_HIGH, STRICTNESS_LOW

    strictness = check_in_strictness(mood_check_in)
    if strictness is None:
        return set()
    if strictness >= STRICTNESS_HIGH:
        return set(LIGHT_ENERGY_CUISINES)
    if strictness <= STRICTNESS_LOW:
        return set(COMFORT_MOOD_CUISINES) | set(HEARTY_ENERGY_CUISINES)
    return set()


def _build_candidate_pool(
    profile, prefs=None, seed="", boro="", mood_check_in=None, location=None
):
    """Top picks candidates: the first POOL_SIZE places for a meal (rated
    PICK_MIN_RATING or better, or not rated yet) in the viewer's ranking, the
    same list Explore more shows, plus
    favorites/nearby extras and mood/energy cuisine extras. Places marked not
    interested and cuisines risky for the user's allergies are skipped. With
    *boro*, every candidate comes from that borough."""
    allergies = parse_allergies(getattr(profile, "allergies", "") if profile else "")
    excluded = strong_allergy_cuisines(allergies)
    hidden = prefs.hidden if prefs is not None else set()
    multiplier = _shuffle_multiplier(seed)
    # Room for mood extras beyond the usual favorite/nearby bump.
    pool_cap = MAX_CANDIDATES + (MOOD_POOL_EXTRA if mood_check_in is not None else 0)

    def meal_places(in_boro=boro):
        # The viewer's ranking (as in Explore more), keeping places for a meal
        # (no coffee, bakeries, desserts, gyms) that are not poorly rated.
        rows = (
            _ranked_rows(multiplier, prefs, profile)
            .exclude(rating__lt=PICK_MIN_RATING)
            .exclude(cuisine__in=NON_MEAL_CUISINES | set(excluded))
            .exclude(_name_starts_with(NON_MEAL_PREFIXES))
            .exclude(name__iregex=NOT_A_RESTAURANT_NAME)
        )
        if in_boro:
            rows = rows.filter(boro__iexact=in_boro)
        return rows.order_by(*RANK_ORDER)

    if location is not None:
        nearby = _with_location_distance(meal_places(), location)
        return list(nearby.order_by("distance_squared", *RANK_ORDER)[:POOL_SIZE])

    # The first POOL_SIZE places, at most MAX_PER_CUISINE of one cuisine (so a
    # liked cuisine can't fill the list); short of places, the rest refill it.
    base, extra, per_cuisine = [], [], Counter()
    for row in meal_places()[: POOL_SIZE * 8]:
        cuisine = (row.get("cuisine") or "").strip()
        if per_cuisine[cuisine] < MAX_PER_CUISINE:
            base.append(row)
            per_cuisine[cuisine] += 1
            if len(base) == POOL_SIZE:
                break
        else:
            extra.append(row)
    base += extra[: POOL_SIZE - len(base)]
    by_place = {row["place_id"]: row for row in base}

    if profile is not None and len(by_place) < pool_cap:
        favorites = parse_foods(getattr(profile, "favorite_foods", ""))[0]
        added = 0
        for food in favorites:
            if added >= FAVORITE_EXTRA or len(by_place) >= pool_cap:
                break
            for row in meal_places().filter(_food_q(food))[: FAVORITE_EXTRA * 3]:
                if row["place_id"] in by_place or row["place_id"] in hidden:
                    continue
                by_place[row["place_id"]] = row
                added += 1
                if added >= FAVORITE_EXTRA or len(by_place) >= pool_cap:
                    break

        _home_zip, home_boro = home_zip_boro(getattr(profile, "home_address", ""))
        if boro and home_boro.casefold() != boro.casefold():
            home_boro = ""  # another borough is selected; home extras don't apply
        if home_boro and len(by_place) < pool_cap:
            nearby_added = 0
            for row in meal_places(home_boro)[: NEARBY_EXTRA * 3]:
                if row["place_id"] in by_place or row["place_id"] in hidden:
                    continue
                by_place[row["place_id"]] = row
                nearby_added += 1
                if nearby_added >= NEARBY_EXTRA or len(by_place) >= pool_cap:
                    break

    boost_cuisines = _mood_boost_cuisines(mood_check_in) - set(excluded)
    if boost_cuisines and len(by_place) < pool_cap:
        mood_added = 0
        for row in meal_places().filter(cuisine__in=boost_cuisines)[
            : MOOD_POOL_EXTRA * 4
        ]:
            if row["place_id"] in by_place or row["place_id"] in hidden:
                continue
            by_place[row["place_id"]] = row
            mood_added += 1
            if mood_added >= MOOD_POOL_EXTRA or len(by_place) >= pool_cap:
                break

    return list(by_place.values())[:pool_cap]


def _app_rating_stats(place_id):
    subject = CommunitySubject.objects.filter(
        kind=GOOGLE_KIND, key=google_key(place_id)
    ).first()
    if subject is None:
        return None, 0
    stats = subject.ratings.aggregate(average=Avg("score"), count=Count("id"))
    return stats["average"], stats["count"] or 0


def _estimate_kwargs(place_id, nutrition):
    """score_restaurant kwargs for a Gemini-estimated menu (only without MenuStat)."""
    if nutrition is not None or not place_id:
        return {}
    estimate = menu_estimate.estimate_nutrition_for_place(str(place_id))
    if estimate is None:
        return {}
    return {
        "estimated_menu_score": estimate["score"],
        "estimated_median_kcal": estimate["median_calories"],
        "estimated_meal_count": estimate["meal_count"],
    }


def _reviews_for_pick(google, place_id):
    reviews = list((google or {}).get("reviews") or [])[:5]
    if reviews:
        return reviews
    if not place_id:
        return []
    db_reviews = (
        PlaceReview.objects.filter(place__kind=GOOGLE_KIND, place__place_id=place_id)
        .exclude(text="")
        .order_by("-id")[:5]
    )
    return [
        {
            "text": r.text,
            "author_name": r.author_name,
            "rating": r.rating,
            "relative_time": r.relative_time,
        }
        for r in db_reviews
    ]


def _claude_picks(request, count):
    """Rows for Claude's personalized picks (#129), in Claude's order, each with
    an ``ai_reason``. Empty when Claude isn't configured or the call failed."""
    user = getattr(request, "user", None)
    ai_picks = personalized_picks(user, count) if user is not None else []
    if not ai_picks:
        return []
    reasons = {pick["place_id"]: pick["reason"] for pick in ai_picks}
    rows = {
        row["place_id"]: row
        for row in _scored_restaurants(1).filter(place_id__in=list(reasons))
    }
    picks = [rows[place_id] for place_id in reasons if place_id in rows]
    for pick in picks:
        pick["ai_reason"] = reasons[pick["place_id"]]
    return picks


def _top_picks(request, count=3, boro="", location=None):
    """Return the top *count* picks.

    Logged-in users with a profile get Claude's ranking when it's available and
    no borough is selected (places they marked "Not interested" are dropped).
    Otherwise the daily healthy candidate pool is scored and the best picks
    with different cuisines are kept. Either way each pick gets the score and
    reason tags."""
    profile = _profile_for(request)
    prefs = _feedback_prefs(request)
    mood_check_in = _mood_check_in_for(request)
    user_id = request.user.pk if request.user.is_authenticated else None
    user_coords = location or (
        user_latlng(request.user) if user_id is not None else None
    )
    user_lat = user_coords[0] if user_coords else None
    user_lng = user_coords[1] if user_coords else None
    hidden = prefs.hidden if prefs is not None else set()
    picks = [] if boro or location is not None else _claude_picks(request, count)
    picks = [pick for pick in picks if pick["place_id"] not in hidden]
    ranked_by_claude = bool(picks)
    if not ranked_by_claude:
        picks = _build_candidate_pool(
            profile,
            prefs,
            _ranking_seed(request, boro),
            boro,
            mood_check_in=mood_check_in,
            location=location,
        )
    if not picks:
        return []
    feedback_values = {}
    if user_id is not None:
        feedback_values = _pick_feedback_values(user_id, picks)

    for pick in picks:
        google = pick["google"] = google_card(pick)
        pick["photo_url"] = _photo_url_for(google)
        pick["image"] = "search/images/nyc-restaurant.jpg"
        place_id = pick["place_id"]
        reviews = _reviews_for_pick(google, place_id)
        # Show the review that best explains a healthy pick (see recommend.py).
        pick["review"] = pick_display_review(reviews, profile)

        app_avg, app_count = _app_rating_stats(place_id)
        pick_name = pick.get("name") or ""
        nutrition = menu_nutrition_for_name(pick_name)
        calorie = None if nutrition is None else nutrition["score"]
        ai_health, ai_goals = _ai_scores(place_id, pick_name, reviews)
        pick["health"] = round(ai_health * 100) if ai_health is not None else None
        score_kwargs = dict(
            name=pick_name,
            cuisine=pick.get("cuisine") or "",
            google_rating=google["rating"],
            google_count=google["rating_count"] or 0,
            app_avg=app_avg,
            app_count=app_count,
            reviews=reviews,
            price=google["price"],
            zipcode=pick.get("zipcode") or "",
            boro=pick.get("boro") or "",
            profile=profile,
            calorie_score=calorie,
            menu_match_kind=None if nutrition is None else nutrition["match_kind"],
            menu_year=None if nutrition is None else nutrition["menu_year"],
            meal_count=None if nutrition is None else nutrition["meal_count"],
            feedback=prefs,
            place_id=place_id,
            ai_health=ai_health,
            ai_goals=ai_goals,
            nutrients=_goal_nutrients(profile, pick_name),
            **_estimate_kwargs(place_id, nutrition),
        )
        base_score, base_tags, base_bd = score_restaurant(
            **score_kwargs, mood_check_in=None
        )
        place_lat = google["lat"]
        place_lng = google["lng"]
        score, tags, breakdown = score_restaurant(
            **score_kwargs,
            mood_check_in=mood_check_in,
            user_lat=user_lat,
            user_lng=user_lng,
            place_lat=place_lat,
            place_lng=place_lng,
        )
        nutrition_0_1 = (
            float(calorie)
            if calorie is not None
            else base_bd["health_estimate"] / 100.0
        )
        pick["base_score"] = base_score
        pick["base_reason_tags"] = base_tags
        pick["nutrition"] = nutrition_0_1
        pick["place_lat"] = place_lat
        pick["place_lng"] = place_lng
        pick["score"] = score
        pick["health"] = max(0, min(100, round(score)))  # 94: adjusted score, 0-100
        pick["reason_tags"] = tags
        pick["calorie_score"] = calorie
        pick["confidence"] = breakdown["confidence"]
        pick["health_estimate"] = breakdown["health_estimate"]
        pick["google_rating"] = google["rating"]
        pick["like_bonus"] = breakdown["like_bonus"]
        pick["similar_to"] = breakdown["similar_to"]
        pick["reasons"] = breakdown["reasons"]
        pick["allergy_warnings"] = breakdown["allergy_warnings"]
        pick["feedback"] = feedback_values.get(place_id, 0)
        if location is not None and place_lat is not None and place_lng is not None:
            # Explicit address searches should prioritize nearby candidates,
            # even when no mood/energy check-in is active.
            miles = distance_m(user_lat, user_lng, place_lat, place_lng) / 1609.344
            # Proximity has three times the range of the usual ~100-point
            # restaurant score. Its influence halves at one mile.
            pick["score"] += 300.0 / (1.0 + miles)

    seed = _ranking_seed(request, boro)
    if location is None:
        _store_top_picks_pool(user_id, boro, seed, picks)

    # With a mood check-in, rule-based scores (including mood/energy) win the
    # final order; Claude may still have shortlisted and attached ai_reason.
    if ranked_by_claude and mood_check_in is None and location is None:
        return picks[:count]
    return pick_top(picks, count)


def _attach_photos(picks):
    """Give the shown picks their photo: the stored Google reference, or one
    fetched now (and stored) when the place has none yet. See ensure_photos."""
    photos = ensure_photos([pick["place_id"] for pick in picks])
    for pick in picks:
        name = photos.get(pick["place_id"])
        if name:
            pick["google"]["photo"] = name
            pick["photo_url"] = _photo_url_for(pick["google"])
    return picks


SHUFFLE_MODULUS = 2_147_483_647  # prime, so each daily multiplier is a new order


def _shuffle_multiplier(seed):
    """A seed-specific multiplier: (shuffle_seed * multiplier) % prime is a new
    order."""
    digest = hashlib.sha256(str(seed).encode("utf-8")).hexdigest()
    return 1 + int(digest, 16) % (SHUFFLE_MODULUS - 1)


# Rating bands for the Explore score: (minimum stars, points).
EXPLORE_RATING_POINTS = ((4.5, 2), (4.0, 1))
EXPLORE_LOW_RATING = 3.5  # below this: -1
# Top picks skip places rated below this (unrated places stay in).
PICK_MIN_RATING = 3.8
RESTAURANT_FIELDS = (
    "place_id",
    "name",
    "address",
    "boro",
    "street",
    "zipcode",
    "cuisine",
    "latitude",
    "longitude",
    "rating",
    "rating_count",
    "price_level",
    "maps_url",
    "photo_name",
)


def google_card(row):
    """The Google fields a card shows, from a Restaurant row (dict)."""
    return {
        "id": row["place_id"],
        "name": row.get("name") or "",
        "address": row.get("address") or "",
        "rating": row.get("rating"),
        "rating_count": row.get("rating_count"),
        "price": PRICE_LEVEL_LABELS.get(row.get("price_level") or "", ""),
        "lat": row.get("latitude"),
        "lng": row.get("longitude"),
        "maps_url": row.get("maps_url") or "",
        "photo": row.get("photo_name") or "",
        "reviews": [],
    }


def _scored_restaurants(multiplier):
    """One row per open restaurant with a DB-only score (no Google calls).

    explore_score: Google rating 4.5+ +2 / 4.0+ +1 / below 3.5 -1, healthy
    cuisine +1, unhealthy or non-meal cuisine (coffee, desserts, ...) -1,
    coffee / dessert chain filed under another cuisine -1, fast-food chain -2.
    Places Google lists as closed are left out. ``shuffle`` orders ties; the
    same *multiplier* gives the same order.
    """
    fast_food = _name_starts_with(FAST_FOOD_PREFIXES)
    low_cuisines = UNHEALTHY_CUISINES | NON_MEAL_CUISINES
    non_meal_chain = _name_starts_with(NON_MEAL_PREFIXES) & ~Q(cuisine__in=low_cuisines)
    (top_stars, top_points), (good_stars, good_points) = EXPLORE_RATING_POINTS
    rows = Restaurant.pool.filter(
        business_status__in=(Restaurant.OPERATIONAL, "")
    ).values(*RESTAURANT_FIELDS)
    return rows.annotate(
        explore_score=Case(
            When(rating__gte=top_stars, then=top_points),
            When(rating__gte=good_stars, then=good_points),
            When(rating__lt=EXPLORE_LOW_RATING, then=-1),
            default=0,
            output_field=IntegerField(),
        )
        + Case(
            When(cuisine__in=HEALTHY_CUISINES, then=1),
            When(cuisine__in=low_cuisines, then=-1),
            default=0,
            output_field=IntegerField(),
        )
        + Case(When(non_meal_chain, then=-1), default=0, output_field=IntegerField())
        + Case(When(fast_food, then=-2), default=0, output_field=IntegerField()),
        shuffle=Mod(F("shuffle_seed") * multiplier, SHUFFLE_MODULUS),
    )


def _ranking_seed(request=None, boro=""):
    """One seed per viewer, day and borough, shared by Top picks and Explore
    more so both read the same ranking."""
    user = getattr(request, "user", None)
    user_id = user.pk if user is not None and user.is_authenticated else None
    return f"{daily_seed(_today(), user_id)}:{(boro or '').casefold()}"


def _ranked_rows(multiplier, prefs=None, profile=None):
    """Every restaurant with ``rank`` (the DB score) and ``order_key``.

    Places marked Not interested are left out. Within one score, places are
    shuffled daily; a place in a cuisine the viewer liked, or matching a
    favorite food, gets its shuffle number divided by TASTE_PULL (twice for
    both), so it tends to come earlier while staying mixed in with the rest.
    Taste never lifts a place above a better score. Order with RANK_ORDER.
    """
    rows = _scored_restaurants(multiplier)
    liked = favorite = None
    if prefs is not None:
        rows = rows.exclude(place_id__in=prefs.hidden)
        liked_cuisines = [cuisine for cuisine in prefs.liked if cuisine]
        if liked_cuisines:
            liked = Q(cuisine__in=liked_cuisines)
    foods = parse_foods(getattr(profile, "favorite_foods", ""))[0]
    if foods:
        favorite = Q(place_id__in=[])
        for food in foods:
            favorite |= _food_q(food)
    pull = TASTE_PULL
    whens = []
    if liked is not None and favorite is not None:
        whens.append(When(liked & favorite, then=F("shuffle") / (pull * pull)))
    for match in (liked, favorite):
        if match is not None:
            whens.append(When(match, then=F("shuffle") / pull))
    order_key = (
        Case(*whens, default=F("shuffle"), output_field=BigIntegerField())
        if whens
        else F("shuffle")
    )
    return rows.annotate(rank=F("explore_score"), order_key=order_key)


RANK_ORDER = ("-rank", "order_key", "place_id")
TASTE_PULL = 3  # liked / favorite places sit about 3x earlier within a score
MAX_PER_CUISINE = 5  # Top picks candidates: at most this many of one cuisine


def _with_location_distance(rows, location):
    """Approximate local distance for ordering NYC restaurants in SQL."""
    lat, lng = location
    north = F("latitude") - lat
    east = (F("longitude") - lng) * math.cos(math.radians(lat))
    return rows.filter(latitude__isnull=False, longitude__isnull=False).annotate(
        distance_squared=north * north + east * east
    )


def _explore_rows(request=None, boro=""):
    """All restaurants for "Explore more", in the viewer's ranking: best DB
    score first; within a score, shuffled with the same daily per-viewer seed
    as Top picks and nudged toward their taste (see ``_ranked_rows``), so
    pages stay put within a day."""
    multiplier = _shuffle_multiplier(_ranking_seed(request, boro))
    prefs = _feedback_prefs(request) if request is not None else None
    profile = _profile_for(request) if request is not None else None
    return _ranked_rows(multiplier, prefs, profile).order_by(*RANK_ORDER)


def _one_per_chain(rows, shown_ids=(), order=RANK_ORDER):
    shown_names = {
        name.casefold()
        for name in Restaurant.objects.filter(place_id__in=list(shown_ids))
        .exclude(name="")
        .values_list("name", flat=True)
    }
    if shown_names:
        same_name = Q()
        for name in shown_names:
            same_name |= Q(name__iexact=name)
        rows = rows.exclude(same_name)
    # A nameless row is its own "chain", so such rows are never merged.
    chain = Coalesce(NullIf(Lower(Trim("name")), Value("")), "place_id")
    return (
        rows.annotate(
            branch_number=Window(
                RowNumber(),
                partition_by=chain,
                order_by=order,
            )
        )
        .filter(branch_number=1)
        .order_by(*order)
    )


TOP_PICKS_SESSION_KEY = "top_picks_today"


@vary_on_headers("X-Explore-Page")
def home(request):
    selected_boro = request.GET.get("boro", "").strip()
    address = request.GET.get("address", "").strip()[:512]
    address_error = ""
    address_location = None
    if address:
        try:
            match = locate_place(address)
            if match:
                address_location = (match["lat"], match["lng"])
            else:
                address_error = "We couldn't find that address in New York City."
        except PlacesError:
            address_error = "Address lookup is temporarily unavailable."
    borough_options = list(
        Restaurant.pool.exclude(boro="")
        .values_list("boro", flat=True)
        .distinct()
        .order_by("boro")
    )
    if selected_boro not in borough_options:
        selected_boro = ""
    restaurant_rows = _explore_rows(request, selected_boro)
    if selected_boro:
        restaurant_rows = restaurant_rows.filter(boro__iexact=selected_boro)
    # In-place pagination keeps the Top picks already visible in the browser.
    # Full home visits render them at any Explore page.
    explore_only = request.headers.get("X-Explore-Page") == "1"
    top_picks = []
    seed = _ranking_seed(request, selected_boro)
    if address_location is not None:
        seed += f":{address_location}"
    saved = request.session.get(TOP_PICKS_SESSION_KEY) or {}
    if not explore_only or saved.get("seed") != seed:
        picks = _top_picks(
            request, count=3, boro=selected_boro, location=address_location
        )
        excluded_ids = [pick["place_id"] for pick in picks]
        request.session[TOP_PICKS_SESSION_KEY] = {
            "seed": seed,
            "place_ids": excluded_ids,
        }
        if not explore_only and picks:
            top_picks = _attach_photos(picks)
    else:
        excluded_ids = saved.get("place_ids", [])
    restaurant_rows = restaurant_rows.exclude(place_id__in=excluded_ids)
    order = RANK_ORDER
    if address_location is not None:
        restaurant_rows = _with_location_distance(restaurant_rows, address_location)
        order = ("distance_squared", *RANK_ORDER)
    restaurant_rows = _one_per_chain(restaurant_rows, excluded_ids, order)
    page_obj = Paginator(restaurant_rows, 16).get_page(request.GET.get("page"))
    restaurants = list(page_obj.object_list)
    liked = set()
    if request.user.is_authenticated:
        liked = set(
            RecommendationFeedback.objects.filter(
                user_id=request.user.pk, value=RecommendationFeedback.LIKE
            ).values_list("place_id", flat=True)
        )
    for row in restaurants:
        row["image"] = "search/images/nyc-restaurant.jpg"
        row["liked"] = row["place_id"] in liked  # heart under the photo
        row["google"] = google_card(row)  # stored Google data: no API calls
        row["photo_url"] = _photo_url_for(row["google"])
    # 63: Explore health: stored MiniLM scores for this page, one query.
    _scores = dict(
        HealthScore.objects.filter(
            place_id__in=[row["place_id"] for row in restaurants]
        ).values_list("place_id", "score")
    )
    for row in restaurants:
        _s = _scores.get(row["place_id"])
        row["health"] = round(_s * 100) if _s is not None else None

    today_mood = _mood_check_in_for(request)
    cook_at_home = _cook_at_home_context(request, selected_boro, today_mood)
    personalized_picks = any(pick.get("ai_reason") for pick in top_picks)

    return render(
        request,
        "search/home.html",
        {
            "restaurants": restaurants,
            "page_obj": page_obj,
            "borough_options": borough_options,
            "selected_boro": selected_boro,
            "address": address,
            "address_error": address_error,
            "top_picks": top_picks,
            "has_top_picks": bool(excluded_ids),
            "picks_date": _today(),
            "personalized_picks": personalized_picks,
            "top_picks_subtitle": _top_picks_subtitle(personalized_picks, today_mood),
            "today_mood": today_mood,
            "cook_at_home": cook_at_home,
            "location_map": map_bootstrap(
                request.user if request.user.is_authenticated else None
            ),
            "user_location": (
                user_latlng(request.user) if request.user.is_authenticated else None
            ),
            # Banner text, plus today's mood / energy dropdowns when logged in.
            **_checkin_context(request),
        },
    )


def _apply_mood_overlay_to_pool(pool, mood_check_in, user_lat=None, user_lng=None):
    """Refresh the cached picks' ranking score, Health+ badge and mood tags."""
    refreshed = []
    for raw in pool:
        pick = dict(raw)
        delta, mood_tags, _rows, _mi, _dd = mood_overlay(
            mood_check_in,
            cuisine=pick.get("cuisine") or "",
            name=pick.get("name") or "",
            nutrition=pick.get("nutrition", 0.5),
            calorie_score=pick.get("calorie_score"),
            user_lat=user_lat,
            user_lng=user_lng,
            place_lat=pick.get("place_lat"),
            place_lng=pick.get("place_lng"),
        )
        base = float(pick.get("base_score") or 0.0)
        pick["score"] = base + delta
        pick["health"] = max(0, min(100, round(pick["score"])))
        base_tags = list(pick.get("base_reason_tags") or [])
        pick["reason_tags"] = list(dict.fromkeys([*base_tags, *mood_tags]))
        refreshed.append(pick)
    return refreshed


def _cook_at_home_context(request, selected_boro, today_mood):
    cook_at_home = {
        "show": False,
        "markets": [],
        "stores": [],
        "find_food_url": "",
        "area": "",
    }
    if not is_cook_at_home_check_in(today_mood):
        return cook_at_home
    profile = _profile_for(request)
    area = selected_boro
    if not area and profile is not None:
        _zip, area = home_zip_boro(getattr(profile, "home_address", ""))
    user_id = request.user.pk if request.user.is_authenticated else None
    picks = cook_at_home_picks(area, day=_today(), user_id=user_id)
    return {
        "show": True,
        "markets": picks["markets"],
        "stores": picks["stores"],
        "find_food_url": find_food_cook_url(area),
        "area": area,
    }


def _top_picks_subtitle(personalized_picks, today_mood):
    if personalized_picks:
        return (
            "Ranked by AI using your profile. "
            "Always confirm allergies with the restaurant."
        )
    if (
        today_mood
        and today_mood.mood is not None
        and today_mood.energy_level is not None
    ):
        return "Ranked with today's mood and energy check-in."
    if today_mood and (
        today_mood.mood is not None or today_mood.energy_level is not None
    ):
        return "Ranked with today's check-in."
    return "Your next unforgettable food experience starts here!"


@login_required
def rerank_top_picks(request):
    """Cheap Top Picks reorder after mood/energy check-in (cached base pool)."""
    selected_boro = request.GET.get("boro", "").strip()
    seed = _ranking_seed(request, selected_boro)
    user_id = request.user.pk
    pool = _load_top_picks_pool(user_id, selected_boro, seed)
    if not pool:
        # Cold cache: rebuild once via the full path, then reload.
        _top_picks(request, count=3, boro=selected_boro)
        pool = _load_top_picks_pool(user_id, selected_boro, seed)
    # Drop places marked Not interested since the pool was cached (#211).
    prefs = _feedback_prefs(request)
    hidden = prefs.hidden if prefs is not None else set()
    if pool and hidden:
        pool = [pick for pick in pool if pick.get("place_id") not in hidden]
        _store_top_picks_pool(user_id, selected_boro, seed, pool)
    today_mood = _mood_check_in_for(request)
    user_coords = user_latlng(request.user)
    user_lat = user_coords[0] if user_coords else None
    user_lng = user_coords[1] if user_coords else None
    if pool:
        scored = _apply_mood_overlay_to_pool(pool, today_mood, user_lat, user_lng)
        top_picks = _attach_photos(pick_top(scored, 3))
    else:
        top_picks = []
    # The cached ranking may predate a Like or unlike. Render the saved state.
    feedback_values = _pick_feedback_values(user_id, top_picks)
    for pick in top_picks:
        pick["feedback"] = feedback_values.get(pick["place_id"], 0)
    request.session[TOP_PICKS_SESSION_KEY] = {
        "seed": seed,
        "place_ids": [pick["place_id"] for pick in top_picks],
    }
    personalized = any(pick.get("ai_reason") for pick in top_picks)
    cook_at_home = _cook_at_home_context(request, selected_boro, today_mood)
    html = render(
        request,
        "search/_top_picks_grid.html",
        {
            "top_picks": top_picks,
            "selected_boro": selected_boro,
            "page_obj": None,
        },
    ).content.decode("utf-8")
    cook_html = render(
        request,
        "search/_cook_at_home.html",
        {"cook_at_home": cook_at_home},
    ).content.decode("utf-8")
    return JsonResponse(
        {
            "html": html,
            "subtitle": _top_picks_subtitle(personalized, today_mood),
            "cook_at_home_html": cook_html,
            "cook_at_home_show": cook_at_home["show"],
        }
    )


@login_required
@require_POST
def save_location(request):
    """Save or clear the user's ranking pin (NYC lat/lng on the profile)."""
    if request.POST.get("clear"):
        clear_user_latlng(request.user)
        return JsonResponse({"ok": True, "cleared": True})
    try:
        lat, lng = parse_latlng(request.POST.get("lat"), request.POST.get("lng"))
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    save_user_latlng(request.user, lat, lng)
    return JsonResponse({"ok": True, "lat": lat, "lng": lng})


def score_for_place(
    restaurant,
    place,
    profile=None,
    feedback=None,
    mood_check_in=None,
    user_lat=None,
    user_lng=None,
):
    """Score one restaurant the way the detail page does.

    ``restaurant`` is the Restaurant row, ``place`` its PlaceEnrichment (or
    None). ``profile`` and ``feedback`` add the viewer's personal parts; leave
    them None for the general score (used by ``write_reasons``).
    """
    reviews = []
    google_rating = restaurant.rating
    google_count = restaurant.rating_count or 0
    price = restaurant.price
    place_lat, place_lng = restaurant.latitude, restaurant.longitude
    if place is not None:
        google_rating = place.rating if place.rating is not None else google_rating
        google_count = place.user_rating_count or google_count
        price = place.price_level_display or price
        reviews = [
            {"text": r.text} for r in place.reviews.all() if (r.text or "").strip()
        ][:5]
    place_id = restaurant.place_id
    app_avg, app_count = _app_rating_stats(place_id)
    name = restaurant.name or ""
    nutrition = menu_nutrition_for_name(name)
    calorie = None if nutrition is None else nutrition["score"]
    ai_health, ai_goals = _ai_scores(place_id, name, reviews)
    return score_restaurant(
        name=name,
        cuisine=restaurant.cuisine or "",
        google_rating=google_rating,
        google_count=google_count,
        app_avg=app_avg,
        app_count=app_count,
        reviews=reviews,
        price=price,
        zipcode=restaurant.zipcode or "",
        boro=restaurant.boro or "",
        profile=profile,
        calorie_score=calorie,
        menu_match_kind=None if nutrition is None else nutrition["match_kind"],
        menu_year=None if nutrition is None else nutrition["menu_year"],
        meal_count=None if nutrition is None else nutrition["meal_count"],
        ai_health=ai_health,
        ai_goals=ai_goals,
        nutrients=_goal_nutrients(profile, name),
        feedback=feedback,
        place_id=place_id,
        mood_check_in=mood_check_in,
        **_estimate_kwargs(place_id, nutrition),
        user_lat=user_lat,
        user_lng=user_lng,
        place_lat=place_lat,
        place_lng=place_lng,
    )


GEMINI_PAUSE_KEY = "gemini-paused"
GEMINI_PAUSE_SECONDS = 600  # after a quota error, stop calling for 10 minutes
GEMINI_MISS_SECONDS = 600  # after a failure for one place, retry it later

logger = logging.getLogger(__name__)


def _reason_blurb(place_id, restaurant=None, place=None):
    """Gemini-written reason paragraph for a restaurant, or "".

    Uses the stored one when there is one. Otherwise, if GEMINI_API_KEY is set,
    asks Gemini once (general reasons only, never the viewer's personal ones),
    stores the answer, and returns it. Any failure returns "" so the page shows
    the plain reason list.
    """
    row = (
        ReasonBlurb.objects.filter(place_id=str(place_id))
        .values_list("text", "model_name")
        .first()
    )
    if row and reason_writer.is_current(row[1]):
        return row[0]
    if restaurant is None or not settings.GEMINI_API_KEY:
        return ""  # nothing current, and no way to write one now
    miss_key = f"reason-blurb-miss:{place_id}"
    if cache.get(GEMINI_PAUSE_KEY) or cache.get(miss_key):
        return ""
    _, _, general = score_for_place(restaurant, place)
    try:
        text = reason_writer.write_blurb(
            restaurant.name,
            restaurant.cuisine,
            general["reasons"],
            reason_writer.live_generate(),
        )
    except reason_writer.RateLimited:
        logger.warning("Gemini quota reached; pausing reason paragraphs.")
        cache.set(GEMINI_PAUSE_KEY, True, GEMINI_PAUSE_SECONDS)
        return ""
    except Exception:
        logger.warning("Gemini reason paragraph failed for %s", place_id, exc_info=True)
        cache.set(miss_key, True, GEMINI_MISS_SECONDS)
        return ""
    if not text:
        cache.set(miss_key, True, GEMINI_MISS_SECONDS)
        return ""
    ReasonBlurb.objects.update_or_create(
        place_id=str(place_id),
        defaults={
            "text": text,
            "facts": " · ".join(general["reasons"]),
            "model_name": reason_writer.model_tag(settings.GEMINI_MODEL),
        },
    )
    return text


def _home_back_url(boro, page):
    url = reverse("search:home")
    params = {key: value for key, value in (("boro", boro), ("page", page)) if value}
    return f"{url}?{urlencode(params)}" if params else url


def _search_home_back_url(params):
    if params.get("from") == "home":
        return _home_back_url(params.get("home_boro"), params.get("home_page"))
    return ""


def _back_link(request):
    """Where "Back" on a detail page goes: Top picks if we came from there."""
    # 168: back to the same search (filters kept).
    back = request.GET.get("back", "")
    if not back and request.GET.get("from") != "home":
        # Keyboard navigation may open the detail URL without a back parameter.
        referer = request.headers.get("Referer", "")
        if url_has_allowed_host_and_scheme(referer, allowed_hosts={request.get_host()}):
            source = urlsplit(referer)
            back = urlunsplit(("", "", source.path, source.query, ""))
    if back.startswith("/search/") and url_has_allowed_host_and_scheme(
        back, allowed_hosts={request.get_host()}
    ):
        home_url = _search_home_back_url(QueryDict(urlsplit(back).query))
        if home_url:
            return home_url, "Back to Top picks", True
        return back, "Back to search", False
    if request.GET.get("from") != "home":
        return reverse("search:index"), "Back to search", False
    url = _home_back_url(request.GET.get("boro"), request.GET.get("page"))
    return url, "Back to Top picks", True


GOOGLE_MISS_SECONDS = 600  # after a failed fetch, wait before trying again


def _can_fetch_google():
    return bool(settings.GOOGLE_AUTO_FETCH and settings.GOOGLE_PLACES_API_KEY)


def _fetch_place(place_id):
    """Fetch and store a restaurant from Google; False on failure.

    A failure is remembered for GOOGLE_MISS_SECONDS so a broken place does not
    hit Google on every page view.
    """
    miss_key = f"google-place-miss:{place_id}"
    if not _can_fetch_google() or cache.get(miss_key):
        return False
    try:
        enrich_place_id(place_id)
    except PlacesAPIError:
        logger.warning("Google data fetch failed for %s", place_id, exc_info=True)
        cache.set(miss_key, True, GOOGLE_MISS_SECONDS)
        return False
    return True


def _place_for_detail(place_id):
    """Stored Google details (reviews, website...) for a restaurant.

    With GOOGLE_AUTO_FETCH and a Places key, the first visit fetches and
    stores them (later visits read the stored row). Without them the page
    shows "No Google data".
    """

    def stored():
        return (
            PlaceEnrichment.objects.filter(kind=GOOGLE_KIND, place_id=place_id)
            .prefetch_related("reviews")
            .first()
        )

    place = stored()
    if place is None and _fetch_place(place_id):
        place = stored()
    return place


def _restaurant_or_404(place_id, fetch=False):
    """The stored Restaurant; with ``fetch``, a place found live on Google
    (Find food) is fetched and stored the first time it is opened."""
    restaurant = Restaurant.objects.filter(place_id=place_id).first()
    if restaurant is None and fetch and _fetch_place(place_id):
        restaurant = Restaurant.objects.filter(place_id=place_id).first()
    if restaurant is None or outside_nyc_bounds(
        restaurant.latitude, restaurant.longitude
    ):
        raise Http404("Restaurant not found")
    return restaurant


def _attach_viewer_health_scores(request, items):
    """Set composite Health+ (0–100) on Google restaurant items for this viewer.

    Bulk-loads restaurants and enrichments so Find food can sort by the same
    score the list and detail page show.
    """
    ids = [
        item["place_id"]
        for item in items
        if item.get("kind") == GOOGLE_KIND and item.get("place_id")
    ]
    if not ids:
        return
    restaurants = {
        row.place_id: row for row in Restaurant.objects.filter(place_id__in=ids)
    }
    places = {
        row.place_id: row
        for row in PlaceEnrichment.objects.filter(
            kind=GOOGLE_KIND, place_id__in=ids
        ).prefetch_related("reviews")
    }
    profile = _profile_for(request)
    feedback = _feedback_prefs(request)
    mood_check_in = _mood_check_in_for(request)
    viewer_coords = user_latlng(request.user) if request.user.is_authenticated else None
    user_lat = viewer_coords[0] if viewer_coords else None
    user_lng = viewer_coords[1] if viewer_coords else None
    for item in items:
        place_id = item.get("place_id")
        restaurant = restaurants.get(place_id)
        if restaurant is None:
            continue
        score, _tags, _breakdown = score_for_place(
            restaurant,
            places.get(place_id),
            profile=profile,
            feedback=feedback,
            mood_check_in=mood_check_in,
            user_lat=user_lat,
            user_lng=user_lng,
        )
        item["health"] = max(0, min(100, round(score)))


def _viewer_health_score(request, restaurant):
    """The 0-100 Health score for this viewer, as the restaurant page shows it.

    Only stored Google data is read (no fetch), so opening a side panel stays
    cheap. Returns None if the place cannot be scored.
    """
    place = (
        PlaceEnrichment.objects.filter(kind=GOOGLE_KIND, place_id=restaurant.place_id)
        .prefetch_related("reviews")
        .first()
    )
    viewer_coords = user_latlng(request.user) if request.user.is_authenticated else None
    score, _tags, _breakdown = score_for_place(
        restaurant,
        place,
        profile=_profile_for(request),
        feedback=_feedback_prefs(request),
        mood_check_in=_mood_check_in_for(request),
        user_lat=viewer_coords[0] if viewer_coords else None,
        user_lng=viewer_coords[1] if viewer_coords else None,
    )
    return max(0, min(100, round(score)))


def restaurant_detail(request, place_id):
    restaurant = _restaurant_or_404(place_id, fetch=True)
    place = _place_for_detail(place_id)
    address = restaurant.address.strip() or (
        place.formatted_address.strip() if place else ""
    )
    if not address:
        parts = (
            restaurant.street.strip(),
            restaurant.boro.strip(),
            restaurant.zipcode.strip(),
        )
        address = ", ".join(filter(None, parts))
    menu_picks, menustat_name = top_low_calorie_meals(restaurant.name, limit=5)
    for item in menu_picks:
        item.diets = diets_for_text(
            item.item_name, getattr(item, "item_description", "") or ""
        )
    back_url, back_label, from_top_picks = _back_link(request)
    viewer_coords = user_latlng(request.user) if request.user.is_authenticated else None
    healthiness_score, reason_tags, score_breakdown = score_for_place(
        restaurant,
        place,
        profile=_profile_for(request),
        feedback=_feedback_prefs(request),
        mood_check_in=_mood_check_in_for(request),
        user_lat=viewer_coords[0] if viewer_coords else None,
        user_lng=viewer_coords[1] if viewer_coords else None,
    )
    diet_labels = [
        label
        for _key, label in diet_classify.diets_for(
            diet_classify.label_for_display(place_id)
        )
    ]

    return render(
        request,
        "search/restaurant_detail.html",
        {
            "place_id": place_id,
            "name": restaurant.name,
            "address": address,
            "cuisine": restaurant.cuisine,
            "diet_labels": diet_labels,
            "score_chips": __import__(
                "search.score_chips", fromlist=["build_chips"]
            ).build_chips(score_breakdown),
            "restaurant": restaurant,
            "place": place,
            "menu_picks": menu_picks,
            "menustat_name": menustat_name,
            "healthiness_score": max(0, min(100, round(healthiness_score))),
            "reason_tags": reason_tags,
            "score_breakdown": score_breakdown,
            "reason_blurb": _reason_blurb(place_id, restaurant, place),
            "back_url": back_url,
            "back_label": back_label,
            "from_top_picks": from_top_picks,
        },
    )


@login_required
@require_POST
def pick_feedback(request, place_id):
    """Save a Like / Not interested; pressing it again undoes it.

    Used by the Top picks buttons and the heart on Explore more cards. Likes
    feed the scoring (see FeedbackPrefs in search/recommend.py).
    """
    choice = request.POST.get("value")
    values = {
        "like": RecommendationFeedback.LIKE,
        "not_interested": RecommendationFeedback.NOT_INTERESTED,
    }
    if choice not in values:
        return redirect("search:home")
    restaurant = _restaurant_or_404(place_id)
    existing = RecommendationFeedback.objects.filter(
        user_id=request.user.pk, place_id=place_id
    ).first()
    if existing is not None and existing.value == values[choice]:
        existing.delete()
        saved = 0
    else:
        saved = values[choice]
        RecommendationFeedback.objects.update_or_create(
            user_id=request.user.pk,
            place_id=place_id,
            defaults={
                "value": values[choice],
                "name": restaurant.name or "",
                "cuisine": restaurant.cuisine or "",
            },
        )
    # Keep the mood-rerank cache in sync with Not interested (#211).
    if saved == RecommendationFeedback.NOT_INTERESTED or (
        existing is not None and existing.value == RecommendationFeedback.NOT_INTERESTED
    ):
        selected_boro = request.POST.get("boro", "").strip()
        seed = _ranking_seed(request, selected_boro)
        pool = _load_top_picks_pool(request.user.pk, selected_boro, seed)
        if pool:
            cleaned = [pick for pick in pool if pick.get("place_id") != place_id]
            if saved == RecommendationFeedback.NOT_INTERESTED:
                _store_top_picks_pool(request.user.pk, selected_boro, seed, cleaned)
            else:
                # Undo: invalidate so the next full/rerank rebuild can include it.
                cache.delete(
                    _top_picks_pool_cache_key(request.user.pk, selected_boro, seed)
                )
    if request.headers.get("Accept", "").startswith("application/json"):
        # The heart and the Top picks buttons save in the background (no
        # reload); the new choice shapes Top picks on the next visit.
        return JsonResponse(
            {
                "liked": saved == RecommendationFeedback.LIKE,
                "hidden": saved == RecommendationFeedback.NOT_INTERESTED,
            }
        )
    next_url = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}
    ):
        next_url = reverse("search:home")
    return redirect(next_url)


def restaurant_what_to_order(request, place_id):
    """The Menu box of the detail page (loaded after the page).

    Returns an HTML fragment. The menu comes from MenuStat, is read from the
    restaurant's Google photos (nothing read from Google is stored), or falls
    back to a stored Gemini-estimated menu (community.MenuEstimate).
    """
    restaurant = _restaurant_or_404(place_id)
    address = restaurant.address or (
        f"{restaurant.street}, {restaurant.boro}, NY {restaurant.zipcode}"
    )
    query = f"{restaurant.name}, {address}"
    result = what_to_order.build(
        restaurant.name,
        restaurant,
        _profile_for(request),
        query,
        ai_scores.shared_encoder,
        place_id=place_id,
    )
    return render(request, "search/_what_to_order.html", {"result": result})


@staff_member_required
@require_POST
def refresh_place(request, place_id):
    """Staff-only Google Places refresh (Testing Party #176).

    Anonymous callers used to hit this and bill the Places API. Keep the
    endpoint for admins, but never echo raw API error text to the page.
    """
    try:
        enrich_place_id(place_id)
    except PlacesAPIError:
        messages.error(request, "Couldn't refresh this place right now.")
    else:
        messages.success(request, "Google data updated.")
    return redirect("search:restaurant_detail", place_id=place_id)


def place_panel(request):
    # HTML for the Search page left panel (list click or map dot click).
    from search.place_panel import panel_context

    def _num(name):
        try:
            return float(request.GET.get(name, ""))
        except ValueError:
            return None

    ctx = panel_context(
        request.GET.get("key", "")[:600],
        name=request.GET.get("name", "")[:255],
        address=request.GET.get("address", "")[:512],
        category=request.GET.get("category", "")[:40],
        lat=_num("lat"),
        lng=_num("lng"),
    )
    # 89: liked = favorite heart in the panel.
    _key = request.GET.get("key", "")
    ctx["place_id"] = ""
    if _key.startswith("google:"):
        ctx["place_id"] = _key[len("google:") :]  # noqa: E203
    ctx["liked"] = bool(
        ctx["place_id"]
        and request.user.is_authenticated
        and RecommendationFeedback.objects.filter(
            user_id=request.user.pk,
            place_id=ctx["place_id"],
            value=RecommendationFeedback.LIKE,
        ).exists()
    )
    # #172: show the same Health score as the restaurant page, not the raw AI
    # review score, so the panel and the page agree for this viewer.
    if ctx.get("is_restaurant") and ctx["place_id"]:
        restaurant = Restaurant.objects.filter(place_id=ctx["place_id"]).first()
        if restaurant is not None:
            score = _viewer_health_score(request, restaurant)
            if score is not None:
                ctx["health"] = score
    return render(request, "search/_place_panel.html", ctx)


@require_GET
def market_calendar(request):
    """Send a farmers market visit to Google Calendar (#87)."""
    from search.market_calendar import event_url, find_market, upcoming_sessions

    market = find_market(request.GET.get("key", ""))
    if market is None:
        raise Http404("No such farmers market.")
    chosen = request.GET.get("date", "")
    session = next(
        (s for s in upcoming_sessions(market) if s.day.isoformat() == chosen), None
    )
    if session is None:
        return HttpResponseBadRequest("The market isn't open on that date.")
    try:
        # Left blank, the visit covers the market's full opening hours.
        arrive = parse_time(request.GET.get("arrive", "")) or session.opens
        leave = parse_time(request.GET.get("leave", "")) or session.closes
        if arrive.tzinfo or leave.tzinfo:
            raise ValueError
        valid = session.opens <= arrive < leave <= session.closes
    except ValueError:
        valid = False
    if not valid:
        return HttpResponseBadRequest(
            "Choose times between "
            f"{session.opens:%I:%M %p} and {session.closes:%I:%M %p}, "
            "arriving before you leave."
        )
    repeat = request.GET.get("repeat") == "1"
    return redirect(event_url(market, session, arrive, leave, repeat))


@require_GET
def diet_options(request):
    """JSON: diet keys that match the saved pool for the given cuisine filter."""
    cuisines = [c for c in request.GET.getlist("cuisine") if c]
    selected = (request.GET.get("diet") or "").strip()
    return JsonResponse({"available": find_food.available_diets(cuisines, selected)})


def place_suggest(request):
    """Up to 5 NYC places for the Location field. Local list only, no Google."""
    from django.http import JsonResponse

    from search.nyc_places import suggest_places

    return JsonResponse({"items": suggest_places(request.GET.get("q", "")[:60])})


def search_suggest(request):
    """Up to 5 place names for the Search box (step222). Local data only."""
    from django.http import JsonResponse

    from community.models import Restaurant
    from search.models import FarmersMarket, HealthyStore

    q = (request.GET.get("q") or "").strip()[:60]
    if not q:
        return JsonResponse({"items": []})
    look = "istartswith" if len(q) == 1 else "icontains"
    items, seen = [], set()

    def add(name, kind, key=""):
        low = (name or "").strip().lower()
        if low and low not in seen and len(items) < 5:
            seen.add(low)
            items.append({"name": name.strip(), "kind": kind, "key": key})

    rows = (
        Restaurant.pool.exclude(name="")
        .filter(**{"name__" + look: q})
        .order_by("-rating_count", "name")
        .values_list("name", "place_id")[:10]
    )
    for name, place_id in rows:
        add(name, "Restaurant", "google:" + place_id if place_id else "")
    if len(items) < 5:
        for name in (
            FarmersMarket.pool.filter(**{"market_name__" + look: q})
            .order_by("market_name")
            .values_list("market_name", flat=True)[:10]
        ):
            add(name, "Market")
    if len(items) < 5:
        for name in (
            HealthyStore.objects.filter(**{"store_name__" + look: q})
            .order_by("store_name")
            .values_list("store_name", flat=True)[:10]
        ):
            add(name, "Grocery")
    return JsonResponse({"items": items})
