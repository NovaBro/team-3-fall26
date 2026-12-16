"""Adding a farmers market visit to Google Calendar (issue #87)."""

from datetime import date, datetime, time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from community.keys import farmers_market_key
from nycfood.test_utils import ALL_DATABASES
from search import market_calendar
from search.find_food import market_hours, market_weekdays
from search.market_calendar import (
    NEW_YORK,
    event_url,
    find_market,
    hours_on,
    is_seasonal,
    upcoming_sessions,
)
from search.models import FarmersMarket

# A Tuesday.
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=NEW_YORK)


def make_market(**fields):
    values = {
        "year": 2026,
        "market_name": "Tompkins & Co. Greenmarket",
        "borough": "Manhattan",
        "street_address": "E. 7th St. & Ave. A",
        "days_of_operation": "Sunday",
        "hours_of_operations": "8 a.m. - 4 p.m.",
        "accepts_ebt": "Yes",
        "open_year_round": "Yes",
        **fields,
    }
    return FarmersMarket(**values)


def days(market, now=NOW):
    return [s.day for s in upcoming_sessions(market, now)]


class ScheduleTextTests(SimpleTestCase):
    def test_shared_meridiem(self):
        self.assertEqual(market_hours("2 - 5 p.m."), (14 * 60, 17 * 60))
        self.assertEqual(market_hours("8 a.m - 3 p.m."), (8 * 60, 15 * 60))
        self.assertEqual(market_hours("10:30 a.m. - 3:00 p.m."), (630, 900))

    def test_misspelled_tuesday(self):
        self.assertEqual(market_weekdays("Tusday & Saturday"), {1, 5})

    def test_hours_per_day(self):
        text = "8 a.m. - 2 p.m. (W); 9 a.m. - 2 p.m. (SU)"
        self.assertEqual(hours_on(text, 2), (8 * 60, 14 * 60))
        self.assertEqual(hours_on(text, 6), (9 * 60, 14 * 60))
        self.assertIsNone(hours_on(text, 0))

    def test_unreadable_hours(self):
        self.assertIsNone(hours_on("", 0))
        self.assertIsNone(hours_on("dawn to dusk", 0))


class UpcomingSessionsTests(SimpleTestCase):
    def test_weekly(self):
        sessions = upcoming_sessions(make_market(), NOW)
        self.assertEqual(sessions[0].day, date(2026, 12, 13))
        self.assertEqual(sessions[1].day, date(2026, 12, 20))
        self.assertEqual((sessions[0].opens, sessions[0].closes), (time(8), time(16)))
        self.assertEqual(sessions[0].rrule, "RRULE:FREQ=WEEKLY;BYDAY=SU")

    def test_today_until_closing(self):
        market = make_market(days_of_operation="Tuesday")
        self.assertEqual(days(market)[0], date(2026, 12, 8))
        closed = NOW.replace(hour=16)
        self.assertEqual(days(market, closed)[0], date(2026, 12, 15))

    def test_nth_week_of_month(self):
        market = make_market(days_of_operation="Friday (1st and 3rd of each month)")
        self.assertEqual(
            days(market)[:3],
            [date(2026, 12, 18), date(2027, 1, 1), date(2027, 1, 15)],
        )
        self.assertEqual(
            upcoming_sessions(market, NOW)[0].rrule,
            "RRULE:FREQ=MONTHLY;BYDAY=1FR,3FR",
        )

    def test_seasonal_market_never_repeats(self):
        market = make_market(open_year_round="No")
        self.assertTrue(is_seasonal(market))
        self.assertEqual({s.rrule for s in upcoming_sessions(market, NOW)}, {""})

    def test_year_round_one_day_only(self):
        market = make_market(
            days_of_operation="Wednesday & Sunday (starting 5/5)",
            open_year_round="Yes (Wednesday only)",
        )
        self.assertTrue(is_seasonal(market))
        rules = {s.day.weekday(): s.rrule for s in upcoming_sessions(market, NOW)}
        self.assertEqual(rules, {2: "RRULE:FREQ=WEEKLY;BYDAY=WE", 6: ""})
        april = datetime(2026, 4, 20, 12, 0, tzinfo=NEW_YORK)
        sundays = [d for d in days(market, april) if d.weekday() == 6]
        self.assertEqual(sundays[0], date(2026, 5, 10))

    def test_unknown_schedule(self):
        self.assertEqual(days(make_market(days_of_operation="")), [])
        self.assertEqual(days(make_market(hours_of_operations="")), [])


class EventUrlTests(SimpleTestCase):
    def query(self, market, **kwargs):
        url = event_url(market, upcoming_sessions(market, NOW)[0], **kwargs)
        self.assertEqual(urlsplit(url).netloc, "calendar.google.com")
        return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}

    def test_event(self):
        query = self.query(make_market())
        self.assertEqual(query["action"], "TEMPLATE")
        self.assertEqual(query["text"], "Tompkins & Co. Greenmarket")
        self.assertEqual(query["dates"], "20261213T080000/20261213T160000")
        self.assertEqual(query["ctz"], "America/New_York")
        self.assertEqual(query["location"], "E. 7th St. & Ave. A, Manhattan, NY")
        self.assertIn("Accepts EBT", query["details"])
        self.assertNotIn("recur", query)

    def test_repeat(self):
        query = self.query(make_market(), repeat=True)
        self.assertEqual(query["recur"], "RRULE:FREQ=WEEKLY;BYDAY=SU")

    def test_seasonal_ignores_repeat_and_warns(self):
        query = self.query(make_market(open_year_round="No"), repeat=True)
        self.assertNotIn("recur", query)
        self.assertIn("Seasonal", query["details"])

    def test_location_override(self):
        query = self.query(make_market(market_name="Saratoga Farm Stand"))
        self.assertEqual(query["location"], "1965 Fulton St, Brooklyn, NY 11233")


class MarketCalendarViewTests(TestCase):
    databases = ALL_DATABASES

    def setUp(self):
        self.market = make_market()
        self.market.save()
        self.key = farmers_market_key(
            2026, self.market.market_name, self.market.street_address
        )
        clock = patch.object(market_calendar, "datetime", wraps=datetime)
        clock.start().now.return_value = NOW
        self.addCleanup(clock.stop)

    def get(self, **params):
        params = {"key": self.key, "date": "2026-12-13", **params}
        return self.client.get(reverse("search:market_calendar"), params)

    def test_full_hours_by_default(self):
        response = self.get()
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(market_calendar.CALENDAR_URL))
        self.assertIn("20261213T080000%2F20261213T160000", response["Location"])

    def test_chosen_times_and_repeat(self):
        url = self.get(arrive="09:30", leave="10:15", repeat="1")["Location"]
        self.assertIn("20261213T093000%2F20261213T101500", url)
        self.assertIn("recur=RRULE", url)

    def test_bad_times(self):
        for arrive, leave in [
            ("07:00", "09:00"),
            ("15:00", "17:00"),
            ("11:00", "10:00"),
            ("25:00", "10:00"),
        ]:
            with self.subTest(arrive=arrive, leave=leave):
                response = self.get(arrive=arrive, leave=leave)
                self.assertEqual(response.status_code, 400)

    def test_bad_date(self):
        for value in ("2026-12-14", "nope", ""):
            with self.subTest(value=value):
                self.assertEqual(self.get(date=value).status_code, 400)

    def test_unknown_market(self):
        for key in ("", "google:p1", "2026|Nowhere|X", "x|y|z"):
            with self.subTest(key=key):
                self.assertEqual(self.get(key=key).status_code, 404)

    def test_inactive_market_not_found(self):
        FarmersMarket.objects.update(active=False)
        self.assertIsNone(find_market(self.key))

    def test_get_only(self):
        response = self.client.post(reverse("search:market_calendar"))
        self.assertEqual(response.status_code, 405)

    def panel(self, **params):
        params = {"key": self.key, "category": "farmers_market", **params}
        return self.client.get(reverse("search:place_panel"), params)

    def test_panel_offers_calendar(self):
        response = self.panel()
        self.assertContains(response, "Add to Google Calendar")
        self.assertContains(response, 'value="2026-12-13"')
        self.assertContains(response, "Sunday · 8 a.m. - 4 p.m.")
        self.assertNotContains(response, "season dates")

    def test_panel_warns_about_seasonal_market(self):
        FarmersMarket.objects.update(open_year_round="No")
        response = self.panel()
        self.assertContains(response, "season dates")
        self.assertContains(response, 'class="pp-cal__repeat" hidden')

    def test_panel_without_known_hours(self):
        FarmersMarket.objects.update(hours_of_operations="")
        response = self.panel()
        self.assertContains(response, "Opening hours")
        self.assertNotContains(response, "Add to Google Calendar")

    def test_panel_for_other_places(self):
        response = self.panel(category="grocery", key="Shop|1 Main St|10001")
        self.assertNotContains(response, "Add to Google Calendar")
