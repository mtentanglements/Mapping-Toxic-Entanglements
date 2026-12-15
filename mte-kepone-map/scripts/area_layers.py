"""
area_layers.py - the spatial (GIS) layers: contamination zones, sampling points, population grids.

The layers live in the repository's layers/ folder, one GeoJSON file each, listed in
layers/layers.csv (the catalog). Researchers prepare them in QGIS and export them as GeoJSON
in EPSG:4326 (longitude/latitude). Each run:

  1. checks every layer against its row in the catalog (file, geometry type, required columns,
     coordinates in longitude/latitude). A layer with a problem is left off the map with a
     warning; it never stops the map from publishing.
  2. works out which places (from Página1 and the Relationships tab) fall inside or near which
     layers: the spatial join. Results go to the graph as
        (:Site)-[:WITHIN | :NEAR {features, km, summary}]->(:AreaLayer)
     and to the map, where a place's panel lists them.
  3. writes the layers and a manifest (layers.json) for the map.

Status in the catalog:
  real       real data, shown as is
  synthetic  a placeholder with invented values (made by make_synthetic_layers.py); shown with a
             SYNTHETIC label so nobody mistakes it for data
  missing    no file yet; listed on the map as "needed" with where to get it

No extra packages: plain Python, so the build stays simple.
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path

from places import public_point

STATUSES = {"real", "synthetic", "missing"}
KINDS = {"zones", "points", "grid", "gap"}
GEOMS = {"Polygon": {"Polygon", "MultiPolygon"}, "Point": {"Point", "MultiPoint"}}
# How far from a place's point to look, by kind of place. A country's centre says little, so only "inside" counts.
RADIUS_KM = {"country": 0, "region": 35, "city": 6, "town": 6}
RADIUS_OTHER_KM = 3


# ---------- catalog ----------
def load_catalog(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = [{k.strip(): (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(f)]
    return [r for r in rows if r.get("id")]


def parse_colors(text: str) -> tuple[str, list]:
    """'high:#b91c1c; low:#fdba74' -> ('classes', [[high, #b91c1c], ...]); numbers -> ('ramp', ...)."""
    stops = []
    for part in text.split(";"):
        if ":" in part:
            k, v = part.rsplit(":", 1)
            stops.append([k.strip(), v.strip()])
    if not stops:
        return "none", []
    try:
        return "ramp", sorted(([float(k), v] for k, v in stops), key=lambda s: s[0])
    except ValueError:
        return "classes", stops


# ---------- geometry helpers ----------
def _rings(geom: dict) -> list[list[list[list[float]]]]:
    """Polygon or MultiPolygon -> list of polygons (each a list of rings)."""
    if geom["type"] == "Polygon":
        return [geom["coordinates"]]
    if geom["type"] == "MultiPolygon":
        return geom["coordinates"]
    return []


def _points(geom: dict) -> list[list[float]]:
    if geom["type"] == "Point":
        return [geom["coordinates"]]
    if geom["type"] == "MultiPoint":
        return geom["coordinates"]
    return [p for poly in _rings(geom) for ring in poly for p in ring]


def _in_ring(lon: float, lat: float, ring) -> bool:
    hit = False
    for i in range(len(ring)):
        (x1, y1), (x2, y2) = ring[i][:2], ring[i - 1][:2]
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def contains(geom: dict, lon: float, lat: float) -> bool:
    for poly in _rings(geom):
        if poly and _in_ring(lon, lat, poly[0]) and not any(_in_ring(lon, lat, h) for h in poly[1:]):
            return True
    return False


def km(lon1, lat1, lon2, lat2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(min(1, math.sqrt(a)))


def nearest_km(geom: dict, lon: float, lat: float) -> float:
    return min((km(lon, lat, p[0], p[1]) for p in _points(geom)), default=math.inf)


def label_points(features: list[dict], step: float = 1.0) -> list[list[float]]:
    """One point per cluster of features (features grouped on a 1-degree grid), for map labels."""
    groups: dict = {}                              # grid cell -> [sum of x, count, northernmost y]
    for f in features:
        pts = _points(f["geometry"])
        if not pts:
            continue
        x, y = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
        g = groups.setdefault((round(x / step), round(y / step)), [0.0, 0, -90.0])
        g[0] += x
        g[1] += 1
        g[2] = max(g[2], max(p[1] for p in pts))
    return [[round(sx / n, 4), round(top, 4)] for sx, n, top in groups.values()]


def bbox(features: list[dict]) -> list[float] | None:
    pts = [p for f in features for p in _points(f["geometry"])]
    if not pts:
        return None
    return [round(min(p[0] for p in pts), 4), round(min(p[1] for p in pts), 4),
            round(max(p[0] for p in pts), 4), round(max(p[1] for p in pts), 4)]


# ---------- checking one layer ----------
def _required_columns(row: dict) -> list[str]:
    cols = [c.strip() for c in row.get("required_fields", "").split(";") if c.strip()]
    if row.get("value_field") and row["value_field"] not in cols:
        cols.append(row["value_field"])
    return cols


def _read_geojson(row: dict, folder: Path) -> tuple[list[dict] | None, str | None]:
    """The layer file's features, or (None, the problem)."""
    lid, file = row["id"], row.get("file", "")
    path = folder / file
    if not file or not path.exists():
        return None, f"Layer '{lid}': file layers/{file or '?'} not found. Add it, or set its status to missing."
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as e:
        return None, f"Layer '{lid}': layers/{file} is not valid GeoJSON ({e}). Export it again from QGIS as GeoJSON."
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list) or not features:
        return None, f"Layer '{lid}': layers/{file} has no features."
    return features, None


def check(row: dict, folder: Path) -> tuple[dict | None, list[str]]:
    """Read and check one layer against its catalog row. Returns (GeoJSON or None, problems)."""
    lid, problems = row["id"], []
    status, kind, geom = row.get("status", "").lower(), row.get("kind", "").lower(), row.get("geometry", "")
    if status not in STATUSES:
        return None, [f"Layer '{lid}': status must be real, synthetic or missing (not '{row.get('status')}')."]
    if kind not in KINDS:
        problems.append(f"Layer '{lid}': kind should be zones, points, grid or gap (not '{row.get('kind')}').")
    if geom not in GEOMS:
        return None, [f"Layer '{lid}': geometry must be Polygon or Point (not '{geom}')."]
    if status == "missing":
        return None, problems

    features, problem = _read_geojson(row, folder)
    if problem:
        return None, [problem]

    keep = [f for f in features if (f.get("geometry") or {}).get("type") in GEOMS[geom]]
    if any(abs(p[0]) > 180 or abs(p[1]) > 90 for f in keep for p in _points(f["geometry"])):
        return None, [f"Layer '{lid}': coordinates are not longitude/latitude. In QGIS, export it with CRS EPSG:4326 (WGS 84)."]
    if len(keep) < len(features):
        problems.append(f"Layer '{lid}': {len(features) - len(keep)} feature(s) are not {geom}s and were left out.")
    for col in _required_columns(row):
        empty = sum(1 for f in keep if (f.get("properties") or {}).get(col) in (None, ""))
        if empty:
            problems.append(f"Layer '{lid}': column '{col}' is empty or missing in {empty} feature(s).")
    if status == "real" and any((f.get("properties") or {}).get("synthetic") for f in keep):
        problems.append(f"Layer '{lid}' is marked real but its features still say synthetic: true. "
                        "Check that the real file replaced the placeholder.")

    # The catalog, not the file, decides whether a layer is synthetic; the map labels it from this flag.
    out = [{"type": "Feature", "geometry": f["geometry"],
            "properties": {**(f.get("properties") or {}), "synthetic": status == "synthetic"}} for f in keep]
    return {"type": "FeatureCollection", "features": out}, problems


# ---------- spatial join ----------
def summarize(row: dict, features: list[dict]) -> str:
    """One line describing the features near a place, e.g. '12 high, 3 low' or 'max 2.4 ppm (5 samples)'."""
    field, unit = row.get("value_field"), row.get("unit", "")
    color_kind, stops = parse_colors(row.get("colors", ""))
    if row.get("kind") == "gap":
        return (features[0]["properties"].get("reason") or "No public data") if features else ""
    values = [f["properties"].get(field) for f in features if field and f["properties"].get(field) not in (None, "")]
    if not values:
        return f"{len(features)} feature(s)"

    if color_kind == "classes":                       # count per class, most severe first
        order = [s[0] for s in stops]
        counts: dict[str, int] = {}
        for v in values:
            counts[str(v)] = counts.get(str(v), 0) + 1
        ranked = sorted(counts, key=lambda c: order.index(c) if c in order else len(order))
        return ", ".join(f"{counts[c]} {c}" for c in ranked)

    numbers = [float(v) for v in values if isinstance(v, (int, float)) or str(v).replace(".", "", 1).isdigit()]
    if not numbers:
        return f"{len(features)} feature(s)"
    if row.get("kind") == "grid":
        return f"{field} {int(sum(numbers)):,} in {len(numbers)} cells"
    return f"max {max(numbers):g} {unit}".strip() + f" ({len(numbers)} samples)"


def join(sites: dict, layers: list[tuple[dict, dict]]) -> dict[str, list[dict]]:
    """For each place (name -> info with lat/lon/site_type): the layers it falls inside or near."""
    out: dict[str, list[dict]] = {}
    for name, info in sites.items():
        point = public_point(info) if info else None
        if point is None:
            continue
        lat, lon = point
        radius = RADIUS_KM.get(info.get("site_type"), RADIUS_OTHER_KM)
        hits = []
        for row, data in layers:
            inside = [f for f in data["features"] if contains(f["geometry"], lon, lat)]
            distances = [(nearest_km(f["geometry"], lon, lat), f) for f in data["features"]] if radius else []
            near = [f for d, f in distances if d <= radius]
            if not inside and not near:
                continue
            features = near or inside          # for a region: everything within reach, not just one cell
            hits.append({"layer": row["id"], "title": row["title"], "status": row["status"].lower(),
                         "match": "within" if inside else "near",
                         "km": None if inside else round(min(d for d, _ in distances if d <= radius), 1),
                         "features": len(features), "summary": summarize(row, features)})
        if hits:
            out[name] = hits
    return out


# ---------- everything ----------
def _manifest_entry(row: dict) -> dict:
    """What the map needs to know about a layer, whether or not it has data."""
    color_kind, stops = parse_colors(row.get("colors", ""))
    return {"id": row["id"], "title": row["title"], "status": row.get("status", "").lower(),
            "kind": row.get("kind", "").lower(), "geometry": row.get("geometry"),
            "value_field": row.get("value_field") or None, "unit": row.get("unit") or "",
            "color_kind": color_kind, "colors": stops,
            "show": row.get("show_at_start", "").lower() in ("yes", "y", "true", "1"),
            "required_fields": [c.strip() for c in row.get("required_fields", "").split(";") if c.strip()],
            "real_source": row.get("real_source", ""), "what_to_get": row.get("what_to_get", ""),
            "licence": row.get("licence", ""), "file": None, "features": 0, "bbox": None, "labels": []}


def build(folder: Path, sites: dict) -> tuple[dict, dict, dict, list[str]]:
    """Returns (files for site/data/layers/, manifest for layers.json, areas per place, warnings)."""
    files, manifest, usable, warnings = {}, [], [], []
    for row in load_catalog(folder / "layers.csv"):
        data, problems = check(row, folder)
        warnings += problems
        entry = _manifest_entry(row)
        if data is not None:
            entry.update(file=f"layers/{row['id']}.geojson", features=len(data["features"]),
                         bbox=bbox(data["features"]), labels=label_points(data["features"]))
            files[f"{row['id']}.geojson"] = data
            usable.append((row, data))
        elif entry["status"] != "missing":
            entry["status"] = "error"              # listed on the map, but left off it
        manifest.append(entry)
    counts = {s: sum(1 for m in manifest if m["status"] == s) for s in ("real", "synthetic", "missing", "error")}
    return files, {"layers": manifest, "counts": counts}, join(sites, usable), warnings
