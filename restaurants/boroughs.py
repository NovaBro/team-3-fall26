"""Which NYC borough a Google place is in."""

import re

BOROUGHS = ("Manhattan", "Brooklyn", "Queens", "Bronx", "Staten Island")
ZIP_RE = re.compile(r"\b(\d{5})(?:-\d{4})?\b")
ADDRESS_POSTAL_RE = re.compile(
    r",\s*([A-Z]{2})\s+(\d{5})(?:-\d{4})?(?:,\s*(?:USA|United States))?\s*$"
)

# ZIP prefix -> borough, for addresses Google gives no borough for.
ZIP_BOROUGHS = (
    (("100", "101", "102"), "Manhattan"),
    (("103",), "Staten Island"),
    (("104",), "Bronx"),
    (("112",), "Brooklyn"),
    (("110", "111", "113", "114", "116"), "Queens"),
)
# Google's sublocality names -> our borough names.
SUBLOCALITY_BOROUGHS = {
    "manhattan": "Manhattan",
    "new york": "Manhattan",
    "brooklyn": "Brooklyn",
    "queens": "Queens",
    "bronx": "Bronx",
    "the bronx": "Bronx",
    "staten island": "Staten Island",
}


def borough_for_zip(zipcode):
    for prefixes, boro in ZIP_BOROUGHS:
        if (zipcode or "").startswith(prefixes):
            return boro
    return ""


def zip_from_address(address):
    matches = ZIP_RE.findall(address or "")
    return matches[-1] if matches else ""


def state_zip_from_address(address):
    """Read a US state and ZIP from the end of a formatted address."""
    match = ADDRESS_POSTAL_RE.search(address or "")
    return match.groups() if match else ("", "")


def address_component(components, kind):
    """``longText`` of the first Google address component of ``kind``."""
    return next(
        (
            item.get("longText", "")
            for item in components or ()
            if kind in item.get("types", [])
        ),
        "",
    )


def borough_for_place(components, zipcode=""):
    """Prefer a borough-level component to the ZIP and a generic city name."""
    for kind in ("sublocality_level_1", "sublocality"):
        name = address_component(components, kind).casefold()
        if name in SUBLOCALITY_BOROUGHS:
            return SUBLOCALITY_BOROUGHS[name]
    locality = address_component(components, "locality").casefold()
    if locality == "new york":
        return borough_for_zip(zipcode) or "Manhattan"
    return SUBLOCALITY_BOROUGHS.get(locality) or borough_for_zip(zipcode)
