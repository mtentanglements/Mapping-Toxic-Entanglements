"""
projections.py - convert coordinates from other systems to longitude/latitude (WGS 84).

Uses pyproj (installed by the build on GitHub) when it is available, so any coordinate system works.
Without it, the common systems for this project still work, from the formulas below:
  WGS 84 and equivalents      EPSG 4326, 4269, 4258, 4171 (longitude/latitude already)
  UTM, any zone               EPSG 326xx / 327xx, and UTM 20N in the Antilles (5490, 4559, 2969, 2970, 2973)
                              also found by name in a shapefile's .prj ("UTM zone 20N")
  Lambert-93                  EPSG 2154 (metropolitan France)
  Web Mercator                EPSG 3857
"""
from __future__ import annotations

import math
import re

A, F = 6378137.0, 1 / 298.257222101          # GRS80; WGS 84 differs by < 0.1 mm here
E2 = F * (2 - F)
E = math.sqrt(E2)
GEOGRAPHIC = {4326, 4269, 4258, 4171, 4624, 4627}


# ---------- reading a coordinate system ----------
def epsg_from_text(text: str) -> int | None:
    """An EPSG code from 'EPSG:2154', '2154', a CSV header hint, or the WKT in a shapefile's .prj."""
    if not text:
        return None
    t = text.strip()
    if t.isdigit():
        return int(t)
    m = re.search(r'AUTHORITY\["EPSG",\s*"(\d+)"\]\s*\]\s*$', t) or re.search(r"EPSG[:\s]*(\d{4,5})", t, re.I)
    if m:
        return int(m.group(1))
    if "PROJCS" not in t.upper() and "GEOGCS" in t.upper():
        return 4326                                       # plain lon/lat
    zone = re.search(r"UTM[ _]?zone[ _]?(\d{1,2})\s*([NS])", t, re.I)
    if zone:
        n, hemi = int(zone.group(1)), zone.group(2).upper()
        return (32600 if hemi == "N" else 32700) + n
    if re.search(r"Lambert[-_ ]?93|RGF93.*Lambert", t, re.I):
        return 2154
    if re.search(r"Pseudo[-_ ]?Mercator|Web[-_ ]?Mercator", t, re.I):
        return 3857
    return None


# ---------- formulas ----------
def _utm_inverse(x: float, y: float, zone: int, south: bool) -> tuple[float, float]:
    k0, x = 0.9996, x - 500000.0
    if south:
        y -= 10000000.0
    ep2 = E2 / (1 - E2)
    m = y / k0
    mu = m / (A * (1 - E2 / 4 - 3 * E2 ** 2 / 64 - 5 * E2 ** 3 / 256))
    e1 = (1 - math.sqrt(1 - E2)) / (1 + math.sqrt(1 - E2))
    phi1 = (mu + (3 * e1 / 2 - 27 * e1 ** 3 / 32) * math.sin(2 * mu)
            + (21 * e1 ** 2 / 16 - 55 * e1 ** 4 / 32) * math.sin(4 * mu)
            + (151 * e1 ** 3 / 96) * math.sin(6 * mu) + (1097 * e1 ** 4 / 512) * math.sin(8 * mu))
    n1 = A / math.sqrt(1 - E2 * math.sin(phi1) ** 2)
    t1, c1 = math.tan(phi1) ** 2, ep2 * math.cos(phi1) ** 2
    r1 = A * (1 - E2) / (1 - E2 * math.sin(phi1) ** 2) ** 1.5
    d = x / (n1 * k0)
    lat = phi1 - (n1 * math.tan(phi1) / r1) * (
        d ** 2 / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1 ** 2 - 9 * ep2) * d ** 4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1 ** 2 - 252 * ep2 - 3 * c1 ** 2) * d ** 6 / 720)
    lon = (d - (1 + 2 * t1 + c1) * d ** 3 / 6
           + (5 - 2 * c1 + 28 * t1 - 3 * c1 ** 2 + 8 * ep2 + 24 * t1 ** 2) * d ** 5 / 120) / math.cos(phi1)
    return math.degrees(lon) + (zone - 1) * 6 - 180 + 3, math.degrees(lat)


def _lcc_inverse(x: float, y: float, lat1=44.0, lat2=49.0, lat0=46.5, lon0=3.0, x0=700000.0, y0=6600000.0):
    """Lambert conformal conic, two standard parallels (defaults: Lambert-93)."""
    def m(p): return math.cos(p) / math.sqrt(1 - E2 * math.sin(p) ** 2)
    def t(p): return math.tan(math.pi / 4 - p / 2) / ((1 - E * math.sin(p)) / (1 + E * math.sin(p))) ** (E / 2)
    p1, p2, p0 = map(math.radians, (lat1, lat2, lat0))
    n = (math.log(m(p1)) - math.log(m(p2))) / (math.log(t(p1)) - math.log(t(p2)))
    fF = m(p1) / (n * t(p1) ** n)
    rho0 = A * fF * t(p0) ** n
    dx, dy = x - x0, rho0 - (y - y0)
    rho = math.copysign(math.hypot(dx, dy), n)
    tt = (rho / (A * fF)) ** (1 / n)
    phi = math.pi / 2 - 2 * math.atan(tt)
    for _ in range(8):
        phi = math.pi / 2 - 2 * math.atan(tt * ((1 - E * math.sin(phi)) / (1 + E * math.sin(phi))) ** (E / 2))
    lam = math.atan2(dx, dy) / n + math.radians(lon0)
    return math.degrees(lam), math.degrees(phi)


def _builtin(epsg: int):
    """A function (x, y) -> (lon, lat) for systems this file knows, or None."""
    if epsg in GEOGRAPHIC:
        return lambda x, y: (x, y)
    if 32601 <= epsg <= 32660 or 32701 <= epsg <= 32760:
        zone, south = epsg % 100, epsg > 32700
        return lambda x, y: _utm_inverse(x, y, zone, south)
    if epsg in (5490, 4559, 2969, 2970, 2973):   # UTM 20N in the Antilles (old datums: within a few hundred metres)
        return lambda x, y: _utm_inverse(x, y, 20, False)
    if epsg == 2154:
        return _lcc_inverse
    if epsg == 3857:
        return lambda x, y: (math.degrees(x / A), math.degrees(2 * math.atan(math.exp(y / A)) - math.pi / 2))
    return None


def to_lonlat(epsg: int | None, prj_text: str = ""):
    """A function (x, y) -> (lon, lat). Raises ValueError if the system can't be converted."""
    try:
        import pyproj
        crs = pyproj.CRS.from_epsg(epsg) if epsg else pyproj.CRS.from_wkt(prj_text)
        transformer = pyproj.Transformer.from_crs(crs, 4326, always_xy=True)
        return lambda x, y: transformer.transform(x, y)
    except ImportError:
        pass
    except Exception as e:
        raise ValueError(f"unknown coordinate system ({e})")
    convert = _builtin(epsg) if epsg else None
    if convert is None:
        raise ValueError(f"coordinate system EPSG:{epsg} needs pyproj (installed on GitHub, not here)")
    return convert


def reproject_geometry(geom: dict, convert) -> dict:
    def walk(c):
        if isinstance(c[0], (int, float)):
            lon, lat = convert(c[0], c[1])
            return [round(lon, 6), round(lat, 6)]
        return [walk(x) for x in c]
    return {"type": geom["type"], "coordinates": walk(geom["coordinates"])}
