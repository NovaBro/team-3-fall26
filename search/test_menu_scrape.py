"""Website menu scrape spike: heuristics, agent, storage, command.

Network and Gemini are never called: fetch/generate are injected fakes.
"""

import json
from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from community.keys import GOOGLE
from community.models import MenuScrape, PlaceEnrichment
from nycfood.test_utils import ALL_DATABASES, make_restaurant
from search import menu_scrape as ms
from search.menustat import clear_menustat_cache
from search.models import MenuItem


def item(name, kind="main", calories=500, description=""):
    return {
        "name": name,
        "kind": kind,
        "calories": calories,
        "description": description,
    }


def extract_answer(items, notes=""):
    return json.dumps({"items": items, "notes": notes})


def discover_answer(urls, notes=""):
    return json.dumps({"urls": urls, "notes": notes})


HOME_HTML = """
<html><body>
  <a href="/about">About</a>
  <a href="/menu">Our Menu</a>
  <a href="/contact">Contact</a>
  <a href="https://order.toasttab.com/x">Order online</a>
</body></html>
"""

MENU_HTML = """
<html><body>
  <h1>Menu</h1>
  <p>Grilled Salmon with vegetables — market fish</p>
  <p>Garden Salad — greens and vinaigrette</p>
  <p>French Fries</p>
  <p>Chocolate Cake</p>
  <p>Iced Tea</p>
</body></html>
"""


class HeuristicTests(SimpleTestCase):
    def test_extract_links_absolutizes_and_dedupes(self):
        links = ms.extract_links(HOME_HTML, "https://cafe.example/")
        urls = [link["url"] for link in links]
        self.assertIn("https://cafe.example/menu", urls)
        self.assertIn("https://order.toasttab.com/x", urls)
        self.assertEqual(len(urls), len(set(urls)))

    def test_heuristic_menu_urls_prefers_menu_words(self):
        links = ms.extract_links(HOME_HTML, "https://cafe.example/")
        urls = ms.heuristic_menu_urls(links, "https://cafe.example/")
        self.assertEqual(urls[0], "https://cafe.example/")
        self.assertIn("https://cafe.example/menu", urls)

    def test_html_to_text_strips_scripts(self):
        html = "<html><script>evil()</script><p>Soup of the day</p></html>"
        text = ms.html_to_text(html)
        self.assertIn("Soup of the day", text)
        self.assertNotIn("evil", text)

    def test_detect_hard_cases_notes_toast_and_pdf(self):
        notes = ms.detect_hard_cases(
            HOME_HTML,
            ["https://cafe.example/menu.pdf", "https://order.toasttab.com/x"],
        )
        self.assertIn("PDF", notes)
        self.assertIn("Toast", notes)

    def test_robots_allows_when_missing_or_open(self):
        def fetch_missing(_url):
            return None, _url

        self.assertTrue(ms.robots_allows("https://cafe.example/menu", fetch_missing))

        def fetch_open(url):
            if url.endswith("robots.txt"):
                return b"User-agent: *\nAllow: /\n", url
            return b"", url

        self.assertTrue(ms.robots_allows("https://cafe.example/menu", fetch_open))

    def test_robots_blocks_disallowed_path(self):
        def fetch(url):
            if url.endswith("robots.txt"):
                return b"User-agent: *\nDisallow: /\n", url
            return b"<html></html>", url

        self.assertFalse(ms.robots_allows("https://cafe.example/", fetch))

    def test_parse_discover_and_extract(self):
        urls, notes = ms.parse_discover_answer(
            discover_answer(["https://cafe.example/menu"], "menu link")
        )
        self.assertEqual(urls, ["https://cafe.example/menu"])
        self.assertEqual(notes, "menu link")
        items, enotes = ms.parse_extract_answer(extract_answer([item("Pasta")], "ok"))
        self.assertEqual(items[0]["name"], "Pasta")
        self.assertEqual(enotes, "ok")
        self.assertEqual(ms.parse_extract_answer("not json"), ([], ""))

    def test_merge_candidate_urls_prefers_gemini_then_heuristic(self):
        allowed = {
            "https://a.example/menu",
            "https://a.example/food",
            "https://a.example/",
        }
        merged = ms.merge_candidate_urls(
            ["https://a.example/", "https://a.example/food"],
            ["https://a.example/menu", "https://evil.example/"],
            allowed,
        )
        self.assertEqual(
            merged,
            ["https://a.example/menu", "https://a.example/", "https://a.example/food"],
        )


class ScrapeAgentTests(SimpleTestCase):
    def setUp(self):
        self.pages = {
            "https://cafe.example/": HOME_HTML.encode(),
            "https://cafe.example/menu": MENU_HTML.encode(),
            "https://cafe.example/robots.txt": b"User-agent: *\nAllow: /\n",
        }

    def fetch(self, url):
        body = self.pages.get(url)
        if body is None and url.rstrip("/") + "/" in self.pages:
            body = self.pages[url.rstrip("/") + "/"]
            url = url.rstrip("/") + "/"
        return body, url

    def test_no_website(self):
        result = ms.scrape_restaurant("Cafe", "", generate=lambda _p: "")
        self.assertEqual(result.status, "no_website")

    def test_robots_blocked(self):
        self.pages["https://cafe.example/robots.txt"] = b"User-agent: *\nDisallow: /\n"
        result = ms.scrape_restaurant(
            "Cafe",
            "https://cafe.example/",
            generate=lambda _p: "",
            fetch=self.fetch,
        )
        self.assertEqual(result.status, "robots_blocked")

    def test_successful_scrape(self):
        calls = []

        def generate(prompt):
            calls.append(prompt)
            if "list of links" in prompt or "pick up to 5 URLs" in prompt:
                return discover_answer(["https://cafe.example/menu"])
            return extract_answer(
                [
                    item("Grilled Salmon", calories=520),
                    item("Garden Salad", calories=280),
                    item("French Fries", kind="side", calories=400),
                    item("Chocolate Cake", kind="dessert", calories=450),
                    item("Iced Tea", kind="drink", calories=5),
                    item("Roasted Chicken", calories=610),
                ]
            )

        result = ms.scrape_restaurant(
            "Cafe",
            "https://cafe.example/",
            generate=generate,
            fetch=self.fetch,
        )
        self.assertEqual(result.status, "ok")
        self.assertGreaterEqual(len(result.items), 5)
        self.assertIn("https://cafe.example/menu", result.source_urls)
        self.assertEqual(len(calls), 2)
        self.assertIn("Toast", result.notes)

    def test_empty_extract(self):
        def generate(prompt):
            if "pick up to 5 URLs" in prompt:
                return discover_answer(["https://cafe.example/menu"])
            return extract_answer([])

        result = ms.scrape_restaurant(
            "Cafe",
            "https://cafe.example/",
            generate=generate,
            fetch=self.fetch,
        )
        self.assertEqual(result.status, "empty")

    def test_no_menu_page_when_homepage_missing(self):
        def fetch(url):
            if url.endswith("robots.txt"):
                return b"User-agent: *\nAllow: /\n", url
            return None, url

        result = ms.scrape_restaurant(
            "Cafe",
            "https://cafe.example/",
            generate=lambda _p: "",
            fetch=fetch,
        )
        self.assertEqual(result.status, "no_menu_page")


class ScrapeStorageCommandTests(TestCase):
    databases = ALL_DATABASES

    def setUp(self):
        clear_menustat_cache()
        self.resto = make_restaurant(place_id="place-scrape-1", name="Local Cafe")
        PlaceEnrichment.objects.create(
            kind=GOOGLE,
            key=f"google:{self.resto.place_id}",
            place_id=self.resto.place_id,
            display_name=self.resto.name,
            website_uri="https://cafe.example/",
        )
        self.pages = {
            "https://cafe.example/": HOME_HTML.encode(),
            "https://cafe.example/menu": MENU_HTML.encode(),
            "https://cafe.example/robots.txt": b"User-agent: *\nAllow: /\n",
        }

    def fetch(self, url):
        return self.pages.get(url), url

    def generate(self, prompt):
        if "pick up to 5 URLs" in prompt:
            return discover_answer(["https://cafe.example/menu"])
        return extract_answer(
            [
                item("Grilled Salmon", calories=520),
                item("Garden Salad", calories=280),
                item("Roasted Chicken", calories=610),
            ]
        )

    def test_save_result_upserts(self):
        result = ms.ScrapeResult(
            status="ok",
            items=[item("Grilled Salmon")],
            source_urls=["https://cafe.example/menu"],
            website_uri="https://cafe.example/",
            notes="fine",
            median_calories=None,
            meal_count=0,
        )
        row = ms.save_result(self.resto.place_id, result, model_name="test-model")
        self.assertEqual(row.status, "ok")
        self.assertTrue(ms.is_current(row.model_name))
        self.assertEqual(MenuScrape.objects.count(), 1)

    def test_command_saves_scrape(self):
        out = StringIO()
        call_command(
            "scrape_menus",
            limit=1,
            sleep=0,
            generate=self.generate,
            fetch=self.fetch,
            stdout=out,
        )
        row = MenuScrape.objects.get(place_id=self.resto.place_id)
        self.assertEqual(row.status, "ok")
        self.assertGreaterEqual(len(row.items), 3)
        self.assertIn("ok=", out.getvalue())

    def test_command_dry_run_does_not_save(self):
        call_command(
            "scrape_menus",
            limit=1,
            sleep=0,
            dry_run=True,
            generate=self.generate,
            fetch=self.fetch,
            stdout=StringIO(),
        )
        self.assertFalse(MenuScrape.objects.exists())

    def test_command_skips_menustat_chain(self):
        make_restaurant(place_id="place-chain", name="UniqueChainXYZ")
        PlaceEnrichment.objects.create(
            kind=GOOGLE,
            key="google:place-chain",
            place_id="place-chain",
            display_name="UniqueChainXYZ",
            website_uri="https://chain.example/",
        )
        MenuItem.objects.create(
            menu_item_id="scrape-chain-1",
            restaurant="UniqueChainXYZ",
            year=2018,
            item_name="Burger",
            food_category="Burgers",
            calories=700,
            protein=20,
        )
        clear_menustat_cache()
        calls = {"n": 0}

        def generate(prompt):
            calls["n"] += 1
            return self.generate(prompt)

        call_command(
            "scrape_menus",
            place_id="place-chain",
            sleep=0,
            generate=generate,
            fetch=self.fetch,
            stdout=StringIO(),
        )
        self.assertEqual(calls["n"], 0)
        self.assertFalse(MenuScrape.objects.filter(place_id="place-chain").exists())
