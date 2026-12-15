"""Agentic website menu scrape for restaurants without MenuStat.

Run ``python manage.py scrape_menus`` on a developer machine. For each
restaurant with a Google ``website_uri``, a bounded agent:

1. Checks robots.txt for the homepage path.
2. Fetches the homepage and discovers likely menu URLs (heuristics + Gemini).
3. Fetches those pages, strips HTML to text, and asks Gemini to extract dishes.

Results go in ``community.MenuScrape``. This spike does **not** change the
Menu box or ranking; use the rows to judge coverage before production wiring.

PDFs and JS-only menus (Toast embeds, etc.) are detected and recorded in
``raw_notes`` / status rather than fully scraped.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from django.conf import settings

from search import menu_estimate

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v1"
USER_AGENT = "NYCFoodMenuScrapeBot/0.1 (+local research; contact via project README)"
FETCH_TIMEOUT = 12
MAX_BYTES = 1_500_000
MAX_TEXT_CHARS = 40_000
MAX_MENU_URLS = 5
MAX_HOMEPAGE_LINKS = 40
MENU_LINK_WORDS = (
    "menu",
    "menus",
    "food",
    "dining",
    "order",
    "our-menu",
    "ourmenu",
    "eat",
    "dishes",
)
PDF_HINT = re.compile(r"\.pdf(\?|$)", re.I)
TOAST_HINT = re.compile(r"toasttab|toast\.com|cdn\.toasttab", re.I)
IFRAME_MENU_HINT = re.compile(r"menu|order|toast", re.I)

DISCOVER_PROMPT = (
    "You help find restaurant menu pages. Given the restaurant name and a "
    "list of links from its website homepage, pick up to 5 URLs most likely "
    "to show the food menu (HTML pages preferred over order apps). Reply "
    "ONLY with JSON: "
    '{"urls": ["https://...", ...], "notes": "short reason"} '
    "Use only URLs from the list. If none look like menus, return "
    '{"urls": [], "notes": "..."}.\n\n'
)

EXTRACT_PROMPT = (
    "You extract restaurant menus from website page text for a NYC food "
    "search app. The pages below are from one restaurant's own website. "
    "List every distinct dish or drink you can identify. For each item give "
    '"name", a short "description" (under 12 words, or ""), "kind" (one of '
    '"main", "side", "drink", "dessert"), and "calories" if the page states '
    "a number (otherwise null). Prefer mains over headers/section titles. "
    "Ignore hours, addresses, and marketing blurbs. Reply ONLY with JSON: "
    '{"items": [{"name": "...", "description": "...", "kind": "main", '
    '"calories": null}], "notes": "short note if the menu looks incomplete '
    'or JS-only"}.\n\n'
)


@dataclass
class ScrapeResult:
    """Outcome of scraping one restaurant website."""

    status: str
    items: list = field(default_factory=list)
    source_urls: list = field(default_factory=list)
    website_uri: str = ""
    notes: str = ""
    median_calories: float | None = None
    meal_count: int = 0


def model_tag(model_name):
    """What we store in MenuScrape.model_name: model plus prompt version."""
    return f"{model_name}|{PROMPT_VERSION}"


def is_current(stored_tag):
    """True if a scrape used the current prompt version."""
    return (stored_tag or "").endswith(f"|{PROMPT_VERSION}")


def _origin(url):
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return urlunparse((parsed.scheme, parsed.netloc, "", "", "", ""))


def robots_allows(url, fetch, user_agent=USER_AGENT):
    """True if robots.txt allows fetching ``url`` (True when robots missing)."""
    origin = _origin(url)
    if not origin:
        return True
    robots_url = origin + "/robots.txt"
    try:
        body, _final = fetch(robots_url)
    except Exception:
        return True
    if body is None:
        return True
    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
    parser = RobotFileParser()
    parser.parse(text.splitlines())
    try:
        return parser.can_fetch(user_agent, url)
    except Exception:
        return True


def default_fetch(url, session=None):
    """GET ``url``; return ``(bytes_or_None, final_url)``. Caps body size."""
    session = session or requests.Session()
    resp = session.get(
        url,
        headers={"User-Agent": USER_AGENT},
        timeout=FETCH_TIMEOUT,
        allow_redirects=True,
        stream=True,
    )
    if resp.status_code >= 400:
        resp.close()
        return None, resp.url
    chunks, total = [], 0
    for chunk in resp.iter_content(chunk_size=65536):
        if not chunk:
            continue
        total += len(chunk)
        if total > MAX_BYTES:
            resp.close()
            return None, resp.url
        chunks.append(chunk)
    resp.close()
    return b"".join(chunks), resp.url


def html_to_text(html):
    """Readable page text from HTML bytes or str."""
    if html is None:
        return ""
    if isinstance(html, bytes):
        html = html.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ", strip=True).split())
    return text[:MAX_TEXT_CHARS]


def extract_links(html, base_url):
    """Absolute http(s) links from ``html``, de-duplicated, capped."""
    if html is None:
        return []
    if isinstance(html, bytes):
        html = html.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")
    seen, links = set(), []
    for a in soup.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        absolute = urljoin(base_url, href)
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            continue
        # Drop fragment for dedupe.
        clean = urlunparse(
            (parsed.scheme, parsed.netloc, parsed.path, parsed.params, parsed.query, "")
        )
        if clean in seen:
            continue
        seen.add(clean)
        label = " ".join((a.get_text(" ", strip=True) or "").split())[:80]
        links.append({"url": clean, "text": label})
        if len(links) >= MAX_HOMEPAGE_LINKS:
            break
    return links


def heuristic_menu_urls(links, base_url):
    """Rank links that look like menus; always include the homepage."""
    scored = []
    for link in links:
        url = link["url"]
        blob = f"{url} {link.get('text') or ''}".lower()
        score = sum(1 for word in MENU_LINK_WORDS if word in blob)
        if PDF_HINT.search(url):
            score += 1
        if score:
            scored.append((score, url))
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    urls = []
    if base_url:
        urls.append(base_url)
    for _, url in scored:
        if url not in urls:
            urls.append(url)
        if len(urls) >= MAX_MENU_URLS:
            break
    return urls[:MAX_MENU_URLS]


def detect_hard_cases(html, urls):
    """Short notes when the site looks scrape-hostile (PDF / Toast / iframe)."""
    notes = []
    joined = " ".join(urls)
    if any(PDF_HINT.search(u) for u in urls):
        notes.append("PDF menu link detected (not fetched in spike)")
    if TOAST_HINT.search(joined):
        notes.append("Toast ordering link detected")
    if html:
        text = (
            html.decode("utf-8", errors="replace") if isinstance(html, bytes) else html
        )
        if TOAST_HINT.search(text):
            notes.append("Toast embed/script on page")
        soup = BeautifulSoup(text, "html.parser")
        for iframe in soup.find_all("iframe", src=True):
            src = iframe.get("src") or ""
            if IFRAME_MENU_HINT.search(src) or TOAST_HINT.search(src):
                notes.append("Menu iframe detected (likely JS-only)")
                break
    return "; ".join(dict.fromkeys(notes))


def parse_discover_answer(text):
    """List of URLs from Gemini discover JSON."""
    try:
        answer = json.loads(text or "")
    except (TypeError, ValueError):
        return [], ""
    if not isinstance(answer, dict):
        return [], ""
    urls = []
    for item in answer.get("urls") or []:
        if isinstance(item, str) and item.startswith("http"):
            urls.append(item.strip())
    notes = str(answer.get("notes") or "").strip()
    return urls[:MAX_MENU_URLS], notes


def parse_extract_answer(text):
    """(raw item dicts, notes) from Gemini extract JSON."""
    try:
        answer = json.loads(text or "")
    except (TypeError, ValueError):
        return [], ""
    if not isinstance(answer, dict):
        return [], ""
    items = answer.get("items")
    if not isinstance(items, list):
        return [], str(answer.get("notes") or "").strip()
    return [i for i in items if isinstance(i, dict)], str(
        answer.get("notes") or ""
    ).strip()


def build_discover_prompt(name, links):
    payload = json.dumps(
        {"name": name or "", "links": links[:MAX_HOMEPAGE_LINKS]},
        ensure_ascii=False,
    )
    return DISCOVER_PROMPT + payload


def build_extract_prompt(name, pages):
    """``pages`` is a list of {url, text}."""
    parts = [f"Restaurant: {name or ''}\n"]
    for page in pages:
        parts.append(f"--- URL: {page['url']} ---\n{page['text']}\n")
    return EXTRACT_PROMPT + "\n".join(parts)


def merge_candidate_urls(heuristic, gemini_urls, allowed):
    """Prefer Gemini picks that appear in ``allowed``, then heuristics."""
    allowed_set = set(allowed)
    merged = []
    for url in gemini_urls + heuristic:
        if url in allowed_set and url not in merged:
            merged.append(url)
        if len(merged) >= MAX_MENU_URLS:
            break
    return merged


def scrape_restaurant(
    name,
    website_uri,
    generate,
    fetch=None,
):
    """Run the bounded scrape agent for one restaurant.

    ``generate(prompt) -> text`` is Gemini (or a test double).
    ``fetch(url) -> (body_bytes|None, final_url)`` defaults to HTTP GET.
    """
    fetch = fetch or default_fetch
    website_uri = (website_uri or "").strip()
    if not website_uri:
        return ScrapeResult(status="no_website", notes="No website_uri")

    if not robots_allows(website_uri, fetch):
        return ScrapeResult(
            status="robots_blocked",
            website_uri=website_uri,
            notes="robots.txt disallows homepage",
        )

    try:
        home_body, home_url = fetch(website_uri)
    except Exception as exc:
        return ScrapeResult(
            status="no_menu_page",
            website_uri=website_uri,
            notes=f"Homepage fetch failed: {exc}",
        )
    if not home_body:
        return ScrapeResult(
            status="no_menu_page",
            website_uri=website_uri,
            notes="Homepage empty or HTTP error",
        )

    base = home_url or website_uri
    links = extract_links(home_body, base)
    heuristic = heuristic_menu_urls(links, base)
    hard = detect_hard_cases(home_body, [link["url"] for link in links] + heuristic)

    gemini_urls, discover_notes = [], ""
    if links:
        try:
            gemini_urls, discover_notes = parse_discover_answer(
                generate(build_discover_prompt(name, links))
            )
        except menu_estimate.RateLimited:
            raise
        except Exception as exc:
            logger.warning("menu discover failed for %s: %s", website_uri, exc)
            discover_notes = f"discover failed: {exc}"

    allowed = {link["url"] for link in links} | set(heuristic) | {base}
    candidates = merge_candidate_urls(heuristic, gemini_urls, allowed)
    # Drop PDF candidates from fetch list (still noted).
    fetch_urls = [u for u in candidates if not PDF_HINT.search(u)]
    if not fetch_urls:
        fetch_urls = [base]

    pages = []
    source_urls = []
    for url in fetch_urls[:MAX_MENU_URLS]:
        if not robots_allows(url, fetch):
            continue
        try:
            body, final = fetch(url)
        except Exception as exc:
            logger.info("skip %s: %s", url, exc)
            continue
        if not body:
            continue
        text = html_to_text(body)
        if len(text) < 40:
            continue
        source_urls.append(final or url)
        pages.append({"url": final or url, "text": text})
        page_hard = detect_hard_cases(body, [final or url])
        if page_hard and page_hard not in hard:
            hard = f"{hard}; {page_hard}" if hard else page_hard

    if not pages:
        notes = "; ".join(
            n for n in (hard, discover_notes, "No fetchable HTML menu text") if n
        )
        return ScrapeResult(
            status="no_menu_page",
            website_uri=website_uri,
            source_urls=source_urls,
            notes=notes[:512],
        )

    try:
        raw_items, extract_notes = parse_extract_answer(
            generate(build_extract_prompt(name, pages))
        )
    except menu_estimate.RateLimited:
        raise
    except Exception as exc:
        notes = "; ".join(n for n in (hard, discover_notes, str(exc)) if n)
        return ScrapeResult(
            status="extract_failed",
            website_uri=website_uri,
            source_urls=source_urls,
            notes=notes[:512],
        )

    items = menu_estimate.clean_items(raw_items)
    notes = "; ".join(n for n in (hard, discover_notes, extract_notes) if n)
    if not items:
        return ScrapeResult(
            status="empty",
            website_uri=website_uri,
            source_urls=source_urls,
            notes=(notes or "Gemini returned no usable items")[:512],
        )

    median, meal_count = menu_estimate.summarize(items)
    return ScrapeResult(
        status="ok",
        items=items,
        source_urls=source_urls,
        website_uri=website_uri,
        notes=notes[:512],
        median_calories=median,
        meal_count=meal_count,
    )


def save_result(place_id, result, model_name=None):
    """Upsert ``MenuScrape`` for ``place_id`` from a ``ScrapeResult``."""
    from community.models import MenuScrape

    model_name = model_name or settings.GEMINI_MODEL
    row, _ = MenuScrape.objects.update_or_create(
        place_id=place_id,
        defaults={
            "items": result.items,
            "median_calories": result.median_calories,
            "meal_count": result.meal_count,
            "website_uri": result.website_uri,
            "source_urls": result.source_urls,
            "status": result.status,
            "model_name": model_tag(model_name),
            "raw_notes": result.notes,
        },
    )
    return row
