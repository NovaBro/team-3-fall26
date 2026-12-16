"""Gemini-judged diet labels (yes/no per diet) for saved restaurants.

Run ``python manage.py classify_diets`` on a developer machine. Gemini reads
the restaurant's Google reviews and its menu: the real MenuStat menu for
chains, else the Gemini-estimated menu (``community.MenuEstimate``), which the
prompt marks as a guess. Answers are stored in ``community.DietLabel``; the web
server only reads them.

A diet is "yes" when the menu or reviews show suitable main options for that
diet (not only places that specialize in it). Halal and kosher need an
explicit mention, and are never a certification.
"""

from __future__ import annotations

import json

from community.keys import GOOGLE
from restaurants.diet_filters import DIETS
from search.ai_scores import menu_texts
from search.menu_estimate import RateLimited, gemini_generate  # noqa: F401

PROMPT_VERSION = "v2"  # bump when the prompt changes; older labels are redone
DIET_KEYS = tuple(DIETS)
MAX_REVIEWS = 8
MAX_REVIEW_CHARS = 400
MAX_MENU_ITEMS = 30
MAX_REASON_CHARS = 120

PROMPT = (
    "You label NYC restaurants for a food-search app's diet filter. For each "
    "restaurant below, decide for every diet ("
    + ", ".join(DIET_KEYS)
    + ") whether a person on that diet can eat there.\n"
    "Rules:\n"
    "- vegetarian, vegan, pescatarian, keto: true if the menu or reviews show "
    "suitable main-dish options a person on that diet could order (for "
    "example veggie burgers, pasta without meat, tofu bowls, fish plates). "
    "They do not need to specialize in the diet. A single side dish or "
    "salad-only add-on is not enough.\n"
    '- Menus marked "estimated" are guesses from the name and cuisine: still '
    "use them when they clearly list fitting mains; reviews and real menus "
    "count more when they conflict.\n"
    "- halal and kosher: true only if the reviews, name or menu explicitly "
    "say halal or kosher. When unsure for halal or kosher, answer false.\n"
    'For each diet you mark true, give a short reason (under 15 words) in "reasons".\n'
    "Reply ONLY with JSON: "
    '{"restaurants": [{"id": "...", '
    + ", ".join(f'"{key}": false' for key in DIET_KEYS)
    + ', "reasons": {"vegetarian": "..."}}]} '
    "with one entry per restaurant, using the given id.\n\nRestaurants:\n"
)


def model_tag(model_name):
    """What we store in DietLabel.model_name: model plus prompt version."""
    return f"{model_name}|diet-{PROMPT_VERSION}"


def is_current(stored_tag):
    """True if a label was made with the current prompt."""
    return (stored_tag or "").endswith(f"|diet-{PROMPT_VERSION}")


def current_labels():
    """DietLabel rows made with the current prompt."""
    from community.models import DietLabel

    return DietLabel.objects.filter(model_name__endswith=f"|diet-{PROMPT_VERSION}")


def diet_q(diet):
    """Q on Restaurant for ``diet``: menu dish match, else no-menu label fallback.

    Prefer places with a stored MenuStat / MenuEstimate dish that supports the
    diet (see ``search.menu_diet_index``). Places with no stored menu still use
    ``DietLabel`` (any prompt version) or the old cuisine fallback for
    unlabeled rows.
    """
    from django.db.models import Q

    from community.models import DietLabel
    from search.menu_diet_index import place_ids_for_diet, places_with_any_menu

    menu_yes = place_ids_for_diet(diet)
    with_menu = places_with_any_menu()
    labels = DietLabel.objects.all()
    label_yes = labels.filter(**{diet: True}).values("place_id")
    fallback = DIETS[diet]["cuisines"] or ()
    no_menu = ~Q(place_id__in=with_menu)
    label_or_cuisine = Q(place_id__in=label_yes) | (
        ~Q(place_id__in=labels.values("place_id")) & Q(cuisine__in=fallback)
    )
    return Q(place_id__in=menu_yes) | (no_menu & label_or_cuisine)


def current_label(place_id):
    """The stored DietLabel for a restaurant if it is current, else None."""
    from community.models import DietLabel

    if not place_id:
        return None
    row = DietLabel.objects.filter(place_id=place_id).first()
    if row is None or not is_current(row.model_name):
        return None
    return row


def label_for_display(place_id):
    """DietLabel to show on the detail page (any prompt version).

    Matches Search ``diet_q``, which still trusts older labels until
    ``classify_diets`` rewrites them. Prefer a current-prompt row when present.
    """
    from community.models import DietLabel

    if not place_id:
        return None
    current = current_labels().filter(place_id=place_id).first()
    if current is not None:
        return current
    return DietLabel.objects.filter(place_id=place_id).first()


def diets_for(label):
    """[(key, label text)] of the diets a DietLabel marks yes."""
    if label is None:
        return []
    return [(key, DIETS[key]["label"]) for key in DIET_KEYS if getattr(label, key)]


def _clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def review_texts(place_id):
    """Up to MAX_REVIEWS saved Google review texts, each clipped."""
    from community.models import PlaceReview

    texts = (
        PlaceReview.objects.filter(place__kind=GOOGLE, place__place_id=place_id)
        .exclude(text="")
        .order_by("id")
        .values_list("text", flat=True)
    )
    return [_clip(t, MAX_REVIEW_CHARS) for t in texts[:MAX_REVIEWS] if t.strip()]


def menu_evidence(place_id, name):
    """(menu lines, source): MenuStat first, else the estimated menu."""
    from community.models import DietLabel, MenuEstimate

    real = menu_texts(name)
    if real:
        return [_clip(t, 160) for t in real[:MAX_MENU_ITEMS]], DietLabel.MENUSTAT
    estimate = MenuEstimate.objects.filter(place_id=place_id).first()
    if estimate and estimate.items:
        lines = []
        for item in estimate.items[:MAX_MENU_ITEMS]:
            line = item.get("name") or ""
            if item.get("description"):
                line = f"{line}. {item['description']}"
            if line:
                lines.append(_clip(line, 160))
        if lines:
            return lines, DietLabel.ESTIMATE
    return [], ""


def build_evidence(restaurant):
    """Prompt input for one {"place_id", "name", "cuisine", "primary_type"} dict."""
    menu, source = menu_evidence(restaurant["place_id"], restaurant.get("name"))
    return {
        "id": restaurant["place_id"],
        "name": restaurant.get("name") or "",
        "cuisine": restaurant.get("cuisine") or "",
        "google_type": restaurant.get("primary_type") or "",
        "reviews": review_texts(restaurant["place_id"]),
        "menu": menu,
        "menu_kind": {"menustat": "real", "estimate": "estimated"}.get(source, ""),
        "menu_source": source,
    }


def build_prompt(evidence):
    """Prompt for a list of build_evidence() dicts."""
    lines = [
        json.dumps({k: v for k, v in e.items() if k != "menu_source"}) for e in evidence
    ]
    return PROMPT + "\n".join(lines)


def parse_answer(text):
    """{id: raw entry dict} from Gemini's JSON answer ({} if unusable)."""
    try:
        answer = json.loads(text or "")
    except (TypeError, ValueError):
        return {}
    entries = answer.get("restaurants") if isinstance(answer, dict) else answer
    result = {}
    for entry in entries or []:
        if isinstance(entry, dict) and entry.get("id") is not None:
            result[str(entry["id"])] = entry
    return result


def clean_entry(entry):
    """{diet: bool, ..., "reasons": {diet: text}}; anything not a real true is False."""
    labels = {key: entry.get(key) is True for key in DIET_KEYS}
    raw_reasons = entry.get("reasons") if isinstance(entry.get("reasons"), dict) else {}
    labels["reasons"] = {
        key: _clip(raw_reasons[key], MAX_REASON_CHARS)
        for key in DIET_KEYS
        if labels[key] and raw_reasons.get(key)
    }
    return labels


def classify_batch(evidence, generate):
    """{id: cleaned labels} for a batch; restaurants Gemini skipped are left out."""
    answer = parse_answer(generate(build_prompt(evidence)))
    wanted = {str(e["id"]) for e in evidence}
    return {rid: clean_entry(entry) for rid, entry in answer.items() if rid in wanted}
