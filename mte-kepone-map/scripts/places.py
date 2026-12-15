"""
places.py - turn place names from Página1 into map coordinates.

Each place is looked up once, with OpenStreetMap's free geocoder (Nominatim), and remembered
in the Places tab. After that it is never looked up again, so the map stays stable.

If a lookup lands in the wrong spot, the fix is in Página1: write the name more fully
("Paris, France" instead of "Paris"). That is a new name, so it gets its own lookup.

Precision on the public map:
  country, region, city, town   shown at the centre of that place
  anything smaller (a street, a building, a plant)  rounded to about 5 km
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from datetime import date

PLACES_COLUMNS = ["Place name", "Matched as", "Type", "Latitude", "Longitude", "Same as",
                  "Source", "Added on", "Map link"]
NOMINATIM = "https://nominatim.openstreetmap.org/search"
ROUND_LOCAL = 0.05          # degrees, about 5 km
TYPES_SHOWN_AS_IS = {"country", "region", "city", "town"}

# Starting list, from the places the project already used (country centres).
# Places without coordinates appear in record lists but not as a dot on the map.
STARTER = [
    ("Brazil", "Brazil", "country", -14.235, -51.925),
    ("United States", "United States", "country", 39.83, -98.58),
    ("France", "France", "country", 46.23, 2.21),
    ("Martinique", "Martinique", "region", 14.64, -61.02),
    ("Guadeloupe", "Guadeloupe", "region", 16.25, -61.58),
    ("Cameroon", "Cameroon", "country", 7.37, 12.35),
    ("Côte d'Ivoire", "Côte d'Ivoire", "country", 7.54, -5.55),
    ("Germany", "Germany", "country", 51.17, 10.45),
    ("East Germany (GDR)", "East Germany (historical)", "country", 52.5, 12.5),
    ("Poland", "Poland", "country", 51.92, 19.15),
    ("Ukraine", "Ukraine", "country", 48.38, 31.17),
    ("USSR", "Soviet Union (historical), placed at Moscow", "country", 55.75, 37.62),
    ("Latin America (region)", "Latin America: no single point", "region", None, None),
    ("Global / multiple", "Several places: no single point", "region", None, None),
]


def key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _num(text) -> float | None:
    text = str(text or "").strip().replace(",", ".")   # the sheet's locale may show 14,64
    try:
        return float(text)
    except ValueError:
        return None


def map_link(lat, lon) -> str:
    if lat is None or lon is None:
        return ""
    return f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=7/{lat}/{lon}"


def starter_rows() -> list[dict]:
    return [{"Place name": n, "Matched as": m, "Type": t,
             "Latitude": "" if la is None else str(la), "Longitude": "" if lo is None else str(lo),
             "Same as": "", "Source": "starter list", "Added on": "", "Map link": map_link(la, lo)}
            for n, m, t, la, lo in STARTER]


class PlaceBook:
    """The Places tab in memory: name -> place info, plus the rows added this run."""

    def __init__(self, rows: list[dict]):
        self.rows = {}
        for r in rows:
            name = (r.get("Place name") or "").strip()
            if name:
                self.rows[key(name)] = {c: str(r.get(c, "") or "").strip() for c in PLACES_COLUMNS}
        self.added: list[dict] = []

    def info(self, name: str) -> dict | None:
        """Final place for a name (following 'Same as'), as the graph and map use it."""
        r = self.rows.get(key(name))
        seen = set()
        while r and r["Same as"] and key(r["Same as"]) in self.rows and key(r["Same as"]) not in seen:
            seen.add(key(r["Same as"]))
            r = self.rows[key(r["Same as"])]
        if r is None:
            return None
        return {"name": r["Place name"], "site_type": r["Type"] or "place",
                "lat": _num(r["Latitude"]), "lon": _num(r["Longitude"]),
                "coordinate_note": r["Matched as"]}

    def _same_place(self, result: dict) -> str | None:
        """Is this lookup the same place as one already in the book (e.g. 'Brasil' = 'Brazil')?"""
        rname = key(result["name"])
        tol = {"country": 8, "region": 3}.get(result["type"], 0.05)   # degrees
        for r in self.rows.values():
            if r["Same as"]:
                continue
            names = {key(r["Place name"]), key(r["Matched as"].split(",")[0])}
            if rname in names:
                la, lo = _num(r["Latitude"]), _num(r["Longitude"])
                if la is None or lo is None:
                    continue
                close = abs(la - result["lat"]) < tol and abs(lo - result["lon"]) < tol
                if close:
                    return r["Place name"]
        return None

    def add(self, name: str, result: dict, today: str) -> dict:
        same = self._same_place(result)
        row = {"Place name": name, "Matched as": result["display_name"], "Type": result["type"],
               "Latitude": str(result["lat"]), "Longitude": str(result["lon"]), "Same as": same or "",
               "Source": "auto", "Added on": today, "Map link": map_link(result["lat"], result["lon"])}
        self.rows[key(name)] = row
        self.added.append(row)
        return row


def classify(place_rank: int) -> str:
    if place_rank <= 4:
        return "country"
    if place_rank <= 12:
        return "region"
    if place_rank <= 16:
        return "city"
    if place_rank <= 20:
        return "town"
    return "local"


class Nominatim:
    """OpenStreetMap's free geocoder. Its rules: at most 1 request a second, and say who you are."""

    def __init__(self, user_agent: str):
        self.user_agent = user_agent
        self._last = 0.0

    def __call__(self, name: str) -> dict | None:
        q = urllib.parse.urlencode({"q": name, "format": "jsonv2", "limit": 1, "accept-language": "en"})
        req = urllib.request.Request(f"{NOMINATIM}?{q}", headers={"User-Agent": self.user_agent})
        for attempt in range(3):
            wait = 1.1 - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    hits = json.load(resp)
                break
            except Exception:  # network hiccup or rate limit: wait and retry
                if attempt == 2:
                    raise
                time.sleep(5 * (attempt + 1))
        if not hits:
            return None
        h = hits[0]
        return {"name": h.get("name") or name, "display_name": h.get("display_name", ""),
                "type": classify(int(h.get("place_rank", 30))),
                "lat": round(float(h["lat"]), 4), "lon": round(float(h["lon"]), 4)}


def public_point(info: dict) -> tuple[float, float] | None:
    """Coordinates as shown on the public map (small places are rounded to about 5 km)."""
    if info.get("lat") is None or info.get("lon") is None:
        return None
    lat, lon = info["lat"], info["lon"]
    if info.get("site_type") not in TYPES_SHOWN_AS_IS:
        lat = round(round(lat / ROUND_LOCAL) * ROUND_LOCAL, 2)
        lon = round(round(lon / ROUND_LOCAL) * ROUND_LOCAL, 2)
    return lat, lon


def resolve(names: list[str], book: PlaceBook, lookup) -> tuple[list[str], list[str]]:
    """Make sure every name is in the book, looking up new ones. Returns (notes, problems)."""
    notes, problems = [], []
    today = date.today().isoformat()
    for name in sorted({" ".join(n.split()) for n in names if n.strip()}, key=str.casefold):
        if key(name) in book.rows:
            continue
        try:
            result = lookup(name)
        except Exception as e:
            problems.append(f"Couldn't reach the place lookup service for '{name}' ({e}). Run the workflow again later.")
            continue
        if result is None:
            problems.append(f"Place '{name}' wasn't found. Write it more fully in Página1, "
                            "e.g. 'Hopewell, Virginia, USA'.")
            continue
        row = book.add(name, result, today)
        where = f"{row['Matched as']} ({row['Type']}, {row['Latitude']}, {row['Longitude']})"
        if row["Same as"]:
            notes.append(f"New place '{name}' → treated as the same place as '{row['Same as']}': {where}")
        else:
            notes.append(f"New place '{name}' → {where}")
    return notes, problems
