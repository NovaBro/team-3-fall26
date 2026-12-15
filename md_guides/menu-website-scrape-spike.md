# Menu website scrape spike

Offline prototype that deep-searches each restaurant’s **own website** for menu
items and stores them for evaluation. It does **not** change ranking or the live
Menu box yet.

## Why

Today’s menu ladder ([`search/what_to_order.py`](../search/what_to_order.py)):

1. **MenuStat** — structured, mostly national chains, often 2017–2018
2. **Google photo OCR** — live Gemini vision; not persisted (Places terms)
3. **Name/cuisine estimate** — Gemini guesses; low confidence

Most NYC independents therefore have no real menu. We already cache
`PlaceEnrichment.website_uri` from Google Places. Scraping the restaurant’s
site (not Places photo content) is a better evidence source than estimates.

## Pipeline

```text
Restaurant pool
    → skip MenuStat-linked names
    → require PlaceEnrichment.website_uri
    → robots.txt check
    → fetch homepage → discover menu URLs (heuristics + Gemini)
    → fetch HTML pages → strip text
    → Gemini extract JSON items
    → community.MenuScrape
```

Code: [`search/menu_scrape.py`](../search/menu_scrape.py), command
`manage.py scrape_menus`, model `community.MenuScrape`.

## Run locally

```bash
# GEMINI_API_KEY in .env (aistudio.google.com)
python manage.py migrate community
python manage.py scrape_menus --limit 5 --dry-run
python manage.py scrape_menus --limit 20
python manage.py scrape_menus --place-id ChIJ... --refresh
```

Inspect rows in Django admin (**Menu scrapes**) or:

```bash
python manage.py shell -c "from community.models import MenuScrape; print(MenuScrape.objects.values_list('place_id','status','meal_count')[:20])"
```

## Quality checklist

For a sample of `--limit 20` successes:

- [ ] Item names match the live website menu (spot-check 5 places)
- [ ] Kinds look sane (mains vs sides/drinks)
- [ ] `source_urls` point at real menu pages
- [ ] Status mix: how many `ok` vs `no_menu_page` / `robots_blocked` / `empty`
- [ ] Notes flag Toast / PDF / iframe cases clearly

## Known limits (spike)

- **JS-only menus** (Toast, Square online ordering iframes): detected, not scraped
- **PDF menus**: noted, not parsed
- **Heavy SPA sites**: homepage HTML may lack dish text
- **Rate limits / politeness**: `--sleep` between restaurants; custom User-Agent;
  robots.txt respected when present
- **Calories**: only when the page states them; otherwise null (same shape as
  `MenuEstimate`)

## Recommended next step (not in this spike)

If quality looks good, insert scraped menus into the Menu box ladder **between
photos and estimate**:

`MenuStat → photos → MenuScrape → MenuEstimate`

and teach ranking / diet classify to treat `status=ok` scrapes as medium
confidence (better than name-only estimates, weaker than MenuStat).
