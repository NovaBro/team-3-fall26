"""Add a farmers market visit to Google Calendar (issue #87).

Opening days and hours come from NYC Open Data as free text. This module turns
them into dated sessions and builds a pre-filled Google Calendar event link.
The user reviews and saves the event on Google's page, so the app needs no
Google sign-in, API key or access to anyone's calendar.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from community.keys import farmers_market_key
from search.find_food import (
    FARMERS_MARKET_LOCATION_OVERRIDES,
    market_hours,
    market_weekdays,
)
from search.models import FarmersMarket

NEW_YORK = ZoneInfo("America/New_York")
CALENDAR_URL = "https://calendar.google.com/calendar/render"
DAYS_AHEAD = 60
MAX_SESSIONS = 8
RRULE_DAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]

# "8 a.m. - 2 p.m. (W); 9 a.m. - 2 p.m. (SU)"
_HOURS_LABEL = re.compile(r"\(([^)]*)\)")
_SHORT_DAYS = {"m": 0, "t": 1, "tu": 1, "w": 2, "th": 3, "f": 4, "sa": 5, "su": 6}
# "Friday (1st and 3rd of each month)"
_NTH = re.compile(r"\b([1-4])(?:st|nd|rd|th)\b", re.I)
# "Wednesday & Sunday (starting 5/5)": the date applies to the day before it.
_STARTING = re.compile(r"(\w+)\s*\(starting\s+(\d{1,2})/(\d{1,2})\)", re.I)


@dataclass(frozen=True)
class Session:
    """One market day, in New York local time."""

    day: date
    opens: time
    closes: time
    rrule: str = ""  # empty when the visit can't safely repeat


def _clock(minutes):
    return time(minutes // 60, minutes % 60)


def _label_days(label):
    short = _SHORT_DAYS.get(label.strip().casefold())
    return {short} if short is not None else market_weekdays(label)


def hours_on(hours_text, weekday):
    """(open, close) minutes on ``weekday`` (Monday is 0), or None if unknown."""
    labelled = False
    for part in (hours_text or "").split(";"):
        label = _HOURS_LABEL.search(part)
        days = _label_days(label.group(1)) if label else set()
        if days:
            labelled = True
            if weekday in days:
                span = market_hours(part)
                break
    else:
        # Hours given only for other days say nothing about this one.
        span = None if labelled else market_hours(hours_text)
    if span is None or span[1] >= 24 * 60:
        return None
    return span


def _year_round_days(market):
    """Weekdays the market runs all year: "Yes", "No", "Yes (Wednesday only)"."""
    text = (market.open_year_round or "").strip().casefold()
    if not text.startswith("yes"):
        return set()
    return market_weekdays(text) or market_weekdays(market.days_of_operation)


def _rrule(weekday, weeks_of_month):
    code = RRULE_DAYS[weekday]
    if weeks_of_month:
        days = ",".join(f"{n}{code}" for n in sorted(weeks_of_month))
        return f"RRULE:FREQ=MONTHLY;BYDAY={days}"
    return f"RRULE:FREQ=WEEKLY;BYDAY={code}"


def upcoming_sessions(market, now=None):
    """The market's next open days that haven't ended yet."""
    now = now or datetime.now(NEW_YORK)
    text = market.days_of_operation or ""
    weekdays = market_weekdays(text)
    weeks_of_month = {int(n) for n in _NTH.findall(text)}
    year_round = _year_round_days(market)
    starts = {
        weekday: (int(month), int(day))
        for word, month, day in _STARTING.findall(text)
        for weekday in market_weekdays(word)
    }

    sessions = []
    for offset in range(DAYS_AHEAD):
        day = now.date() + timedelta(days=offset)
        weekday = day.weekday()
        if weekday not in weekdays:
            continue
        if weeks_of_month and (day.day - 1) // 7 + 1 not in weeks_of_month:
            continue
        if weekday in starts and (day.month, day.day) < starts[weekday]:
            continue
        span = hours_on(market.hours_of_operations, weekday)
        if span is None:
            continue
        if offset == 0 and now.time() >= _clock(span[1]):
            continue
        rrule = _rrule(weekday, weeks_of_month) if weekday in year_round else ""
        sessions.append(Session(day, _clock(span[0]), _clock(span[1]), rrule))
        if len(sessions) == MAX_SESSIONS:
            break
    return sessions


def is_seasonal(market):
    """True if any of the market's days don't run all year."""
    return bool(market_weekdays(market.days_of_operation) - _year_round_days(market))


def find_market(key):
    """The market with this community pin key, or None."""
    year, _, rest = key.partition("|")
    if not rest or not re.fullmatch(r"[0-9]{4}", year):
        return None
    for market in FarmersMarket.pool.filter(year=int(year)):
        if farmers_market_key(year, market.market_name, market.street_address) == key:
            return market
    return None


def event_url(market, session, arrive=None, leave=None, repeat=False):
    """Google Calendar link with the visit filled in, ready to save."""
    override = FARMERS_MARKET_LOCATION_OVERRIDES.get(market.market_name)
    if override:
        location = override["street_address"]
    else:
        location = ", ".join(
            part for part in (market.street_address, market.borough, "NY") if part
        )
    details = [
        f"Market hours: {market.days_of_operation}, {market.hours_of_operations}"
    ]
    if (market.accepts_ebt or "").casefold() == "yes":
        details.append("Accepts EBT")
    if not session.rrule:
        details.append("Seasonal market: check that it is open before you go.")
    start = datetime.combine(session.day, arrive or session.opens)
    end = datetime.combine(session.day, leave or session.closes)
    params = {
        "action": "TEMPLATE",
        "text": market.market_name,
        "dates": f"{start:%Y%m%dT%H%M%S}/{end:%Y%m%dT%H%M%S}",
        "ctz": NEW_YORK.key,
        "location": location,
        "details": "\n".join(details),
    }
    if repeat and session.rrule:
        params["recur"] = session.rrule
    return f"{CALENDAR_URL}?{urlencode(params)}"
