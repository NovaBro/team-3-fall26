"""Well-known NYC places for the Location field's suggestions.

Local and free: typing in the Location field suggests from this list, and a
picked name uses these coordinates without asking Google. Anything else typed
is looked up once with Google on Apply (see search.forms.origin_for_place).
"""

from __future__ import annotations

# (name, kind, area, latitude, longitude)
PLACES = [
    # Parks
    ("Washington Square Park", "Park", "Greenwich Village", 40.7308, -73.9973),
    ("Central Park", "Park", "Manhattan", 40.7812, -73.9665),
    ("Bryant Park", "Park", "Midtown", 40.7536, -73.9832),
    ("Union Square", "Park", "Manhattan", 40.7359, -73.9911),
    ("Madison Square Park", "Park", "Flatiron", 40.7420, -73.9875),
    ("Tompkins Square Park", "Park", "East Village", 40.7265, -73.9817),
    ("Battery Park", "Park", "Financial District", 40.7033, -74.0170),
    ("The High Line", "Park", "Chelsea", 40.7480, -74.0048),
    ("Hudson River Park", "Park", "Manhattan", 40.7295, -74.0110),
    ("Riverside Park", "Park", "Upper West Side", 40.8010, -73.9720),
    ("Morningside Park", "Park", "Morningside Heights", 40.8060, -73.9580),
    ("Prospect Park", "Park", "Brooklyn", 40.6602, -73.9690),
    ("Brooklyn Bridge Park", "Park", "Brooklyn", 40.7003, -73.9967),
    ("McCarren Park", "Park", "Williamsburg", 40.7203, -73.9516),
    ("Domino Park", "Park", "Williamsburg", 40.7144, -73.9680),
    ("Flushing Meadows Corona Park", "Park", "Queens", 40.7400, -73.8407),
    ("Astoria Park", "Park", "Astoria", 40.7794, -73.9218),
    ("Gantry Plaza State Park", "Park", "Long Island City", 40.7454, -73.9585),
    ("Van Cortlandt Park", "Park", "Bronx", 40.8977, -73.8860),
    ("Pelham Bay Park", "Park", "Bronx", 40.8656, -73.8076),
    ("Snug Harbor", "Park", "Staten Island", 40.6437, -74.1027),
    # Landmarks and transit
    ("Times Square", "Landmark", "Midtown", 40.7580, -73.9855),
    ("Grand Central Terminal", "Landmark", "Midtown", 40.7527, -73.9772),
    ("Penn Station", "Landmark", "Midtown", 40.7506, -73.9935),
    ("Empire State Building", "Landmark", "Midtown", 40.7484, -73.9857),
    ("Rockefeller Center", "Landmark", "Midtown", 40.7587, -73.9787),
    ("World Trade Center", "Landmark", "Financial District", 40.7127, -74.0134),
    ("Wall Street", "Landmark", "Financial District", 40.7060, -74.0088),
    ("Chelsea Market", "Landmark", "Chelsea", 40.7424, -74.0060),
    ("Hudson Yards", "Landmark", "Manhattan", 40.7538, -74.0020),
    ("Columbus Circle", "Landmark", "Manhattan", 40.7681, -73.9819),
    ("Lincoln Center", "Landmark", "Upper West Side", 40.7725, -73.9835),
    ("Port Authority Bus Terminal", "Landmark", "Midtown", 40.7570, -73.9903),
    ("Barclays Center", "Landmark", "Brooklyn", 40.6826, -73.9754),
    ("Brooklyn Borough Hall", "Landmark", "Downtown Brooklyn", 40.6928, -73.9903),
    ("Coney Island", "Landmark", "Brooklyn", 40.5755, -73.9707),
    ("Yankee Stadium", "Landmark", "Bronx", 40.8296, -73.9262),
    ("Citi Field", "Landmark", "Queens", 40.7571, -73.8458),
    ("St. George Ferry Terminal", "Landmark", "Staten Island", 40.6437, -74.0736),
    # Universities
    ("NYU", "University", "Greenwich Village", 40.7295, -73.9965),
    ("NYU Tandon", "University", "Downtown Brooklyn", 40.6942, -73.9866),
    ("Columbia University", "University", "Morningside Heights", 40.8075, -73.9626),
    ("The New School", "University", "Greenwich Village", 40.7355, -73.9971),
    ("Baruch College", "University", "Gramercy", 40.7402, -73.9834),
    ("Hunter College", "University", "Upper East Side", 40.7685, -73.9645),
    ("City College", "University", "Harlem", 40.8200, -73.9493),
    ("Pace University", "University", "Financial District", 40.7111, -74.0049),
    ("Fordham University", "University", "Bronx", 40.8615, -73.8854),
    ("Brooklyn College", "University", "Brooklyn", 40.6311, -73.9524),
    ("Pratt Institute", "University", "Brooklyn", 40.6913, -73.9634),
    ("Queens College", "University", "Queens", 40.7365, -73.8203),
    # Neighborhoods
    ("Greenwich Village", "Neighborhood", "10012", 40.7336, -74.0027),
    ("SoHo", "Neighborhood", "10012", 40.7233, -74.0030),
    ("NoHo", "Neighborhood", "10012", 40.7262, -73.9928),
    ("East Village", "Neighborhood", "10003", 40.7265, -73.9815),
    ("West Village", "Neighborhood", "10014", 40.7358, -74.0036),
    ("Lower East Side", "Neighborhood", "10002", 40.7150, -73.9843),
    ("Chinatown", "Neighborhood", "10013", 40.7158, -73.9970),
    ("Tribeca", "Neighborhood", "10013", 40.7163, -74.0086),
    ("Financial District", "Neighborhood", "10004", 40.7075, -74.0113),
    ("Chelsea", "Neighborhood", "10011", 40.7465, -74.0014),
    ("Flatiron", "Neighborhood", "10010", 40.7411, -73.9897),
    ("Gramercy", "Neighborhood", "10010", 40.7368, -73.9845),
    ("Murray Hill", "Neighborhood", "10016", 40.7479, -73.9757),
    ("Midtown", "Neighborhood", "10036", 40.7549, -73.9840),
    ("Hell's Kitchen", "Neighborhood", "10036", 40.7638, -73.9918),
    ("Upper West Side", "Neighborhood", "10024", 40.7870, -73.9754),
    ("Upper East Side", "Neighborhood", "10021", 40.7736, -73.9566),
    ("Harlem", "Neighborhood", "10027", 40.8116, -73.9465),
    ("Washington Heights", "Neighborhood", "10033", 40.8417, -73.9394),
    ("Morningside Heights", "Neighborhood", "10027", 40.8100, -73.9620),
    ("Williamsburg", "Neighborhood", "11211", 40.7081, -73.9571),
    ("Greenpoint", "Neighborhood", "11222", 40.7305, -73.9515),
    ("DUMBO", "Neighborhood", "11201", 40.7033, -73.9881),
    ("Downtown Brooklyn", "Neighborhood", "11201", 40.6928, -73.9871),
    ("Brooklyn Heights", "Neighborhood", "11201", 40.6960, -73.9933),
    ("Park Slope", "Neighborhood", "11215", 40.6710, -73.9814),
    ("Bushwick", "Neighborhood", "11237", 40.6944, -73.9213),
    ("Bed-Stuy", "Neighborhood", "11216", 40.6872, -73.9418),
    ("Crown Heights", "Neighborhood", "11225", 40.6694, -73.9422),
    ("Sunset Park", "Neighborhood", "11220", 40.6455, -74.0124),
    ("Astoria", "Neighborhood", "11103", 40.7644, -73.9235),
    ("Long Island City", "Neighborhood", "11101", 40.7447, -73.9485),
    ("Jackson Heights", "Neighborhood", "11372", 40.7557, -73.8831),
    ("Flushing", "Neighborhood", "11354", 40.7675, -73.8331),
    ("Forest Hills", "Neighborhood", "11375", 40.7181, -73.8448),
    ("Bayside", "Neighborhood", "11361", 40.7635, -73.7714),
    ("Mott Haven", "Neighborhood", "10454", 40.8091, -73.9229),
    ("Fordham", "Neighborhood", "10458", 40.8615, -73.8904),
    ("Riverdale", "Neighborhood", "10471", 40.9005, -73.9066),
    ("St. George", "Neighborhood", "10301", 40.6437, -74.0776),
]

_BY_NAME = {name.casefold(): (lat, lng) for name, _k, _a, lat, lng in PLACES}


def place_origin(text):
    """(lat, lng) when ``text`` is one of the listed places, else None."""
    return _BY_NAME.get(" ".join((text or "").split()).casefold())


def suggest_places(query, limit=5):
    """Up to ``limit`` listed places for ``query``: names that start with it
    come first, then names or areas that contain it."""
    q = " ".join((query or "").split()).casefold()
    if len(q) < 2:
        return []
    starts, contains = [], []
    for name, kind, area, _lat, _lng in PLACES:
        low = name.casefold()
        item = {"name": name, "kind": kind, "area": area}
        if low.startswith(q) or any(w.startswith(q) for w in low.split()):
            starts.append(item)
        elif q in low or q in area.casefold():
            contains.append(item)
    return (starts + contains)[:limit]
