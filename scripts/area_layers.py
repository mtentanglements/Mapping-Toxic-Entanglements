"""
area_layers.py - the spatial (GIS) layers: contamination zones, sampling points, population grids.

The layers are listed in the sheet's Layers tab, one row each (layers/layers.csv is used only if the
sheet has no Layers tab). Each row says where the data comes from: a download link, a file in the
shared Drive folder, or a file in this repository (layer_sources.py reads and converts them).
Each run:

  1. reads every layer and checks it against its row (shape type, required columns). A layer with a
     problem is left off the map, and its row in the Layers tab says why; it never stops the map.
  2. works out which places (from Página1 and the Relationships tab) fall inside or near which
     layers: the spatial join. Results go to the graph as
        (:Site)-[:WITHIN | :NEAR {features, km, summary}]->(:AreaLayer)
     and to the map, where a place's panel lists them.
  3. writes the layers and a manifest (layers.json) for the map.

Status:
  real       real data, shown as is
  synthetic  a placeholder with invented values (made by make_synthetic_layers.py); shown with a
             SYNTHETIC label so nobody mistakes it for data
  inferred   drawn by the project from its own research (e.g. an area where no public data
             exists), not a measured dataset; labelled "Inferred boundary" on the map
  needed     no data yet; listed on the map as "Needed" with where to get it ("missing" also works)
"""
from __future__ import annotations

import csv
import math
import re
from datetime import date
from pathlib import Path

import layer_sources
from places import public_point

STATUSES = {"real", "synthetic", "inferred", "missing"}
KINDS = {"zones", "points", "grid", "gap", "boundaries"}
GEOMS = {"Polygon": {"Polygon", "MultiPolygon"}, "Point": {"Point", "MultiPoint"}}
# How far from a place's point to look, by kind of place. A country's centre says little, so only "inside" counts.
RADIUS_KM = {"country": 0, "region": 35, "city": 6, "town": 6}
RADIUS_OTHER_KM = 3


# ---------- catalog ----------
SHEET_COLUMNS = {   # Layers tab header -> internal key
    "layer id": "id", "title": "title", "status": "status", "kind": "kind", "source": "source",
    "keep only": "keep_only", "rename columns": "rename", "coordinate system": "crs",
    "colour by": "value_field", "color by": "value_field", "colours": "colors", "colors": "colors",
    "unit": "unit", "show at start": "show_at_start", "required columns": "required_fields",
    "where it comes from": "real_source", "what's needed": "what_to_get", "licence": "licence", "license": "licence",
    "columns to show": "show_columns",
}
# Column names that look like personal information: never published unless listed in "Columns to show".
PERSONAL = re.compile(r"(^|_)(nom|name|prenom|surname|firstname|exploit|owner|proprio|propri|adress|address|addr|"
                      r"email|mail|tel|phone|siret|siren|pacage|parcel_owner)", re.I)
BIG_LAYER = 2000          # features; above this, shapes are simplified so the map stays fast


def normalize(raw: dict, row_number: int | None = None) -> dict:
    """A Layers-tab row (or a layers.csv row) -> the keys the rest of this file uses."""
    row = {}
    for k, v in raw.items():
        key = SHEET_COLUMNS.get(str(k).strip().casefold(), str(k).strip())
        row[key] = str(v or "").strip()
    if not row.get("source") and row.get("file"):          # layers.csv names a file in layers/
        row["source"] = "layers/" + row["file"]
    status = row.get("status", "").lower()
    row["status"] = "missing" if status == "needed" else status
    row["_row"] = row_number
    return row


def load_catalog(sheet_rows: list[dict] | None, csv_path: Path) -> list[dict]:
    """Layers from the sheet's Layers tab (row numbers kept, for writing results back), else layers.csv."""
    if sheet_rows is not None:
        rows = [normalize(r, i) for i, r in enumerate(sheet_rows, start=2)]
    elif csv_path.exists():
        with csv_path.open(encoding="utf-8-sig", newline="") as f:
            rows = [normalize(r) for r in csv.DictReader(f)]
    else:
        rows = []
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


# ---------- making big layers light enough for a web map ----------
def _simplify_ring(ring: list, tolerance: float) -> list:
    """Douglas-Peucker on one ring; keeps at least 4 points so the ring stays a closed shape."""
    if len(ring) <= 5:
        return ring
    keep = [False] * len(ring)
    keep[0] = keep[-1] = True
    stack = [(0, len(ring) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = ring[a][:2], ring[b][:2]
        dx, dy = x2 - x1, y2 - y1
        norm = dx * dx + dy * dy
        best, index = 0.0, None
        for i in range(a + 1, b):
            px, py = ring[i][:2]
            if norm:
                t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / norm))
                d = (px - x1 - t * dx) ** 2 + (py - y1 - t * dy) ** 2
            else:
                d = (px - x1) ** 2 + (py - y1) ** 2
            if d > best:
                best, index = d, i
        if index is not None and best > tolerance * tolerance:
            keep[index] = True
            stack += [(a, index), (index, b)]
    out = [p for p, k in zip(ring, keep) if k]
    return out if len(out) >= 4 else ring


def lighten(geom: dict, tolerance: float = 0.00005, digits: int = 5) -> dict:
    """Simplify polygons (tolerance in degrees, 0.00005 = about 5 m) and round coordinates."""
    def rnd(c):
        return [round(c[0], digits), round(c[1], digits)]
    if geom["type"] == "Polygon":
        return {"type": "Polygon", "coordinates": [[rnd(p) for p in _simplify_ring(r, tolerance)] for r in geom["coordinates"]]}
    if geom["type"] == "MultiPolygon":
        return {"type": "MultiPolygon", "coordinates": [[[rnd(p) for p in _simplify_ring(r, tolerance)] for r in poly]
                                                         for poly in geom["coordinates"]]}
    if geom["type"] == "Point":
        return {"type": "Point", "coordinates": rnd(geom["coordinates"])}
    return geom


def value_range(features: list[dict], column: str) -> str:
    """What a column holds, to help choose Colours: 'from 0 to 12.5' or 'values: 1, 2, 3'."""
    values = [f["properties"].get(column) for f in features if f["properties"].get(column) not in (None, "")]
    if not values:
        return f"'{column}' is empty"
    numbers = [v for v in values if isinstance(v, (int, float))]
    if len(numbers) == len(values):
        return f"{column} from {min(numbers):g} to {max(numbers):g}"
    distinct = sorted({str(v) for v in values})
    return f"{column} values: " + ", ".join(distinct[:8]) + (f" (+{len(distinct) - 8} more)" if len(distinct) > 8 else "")


# ---------- checking one layer ----------
def _required_columns(row: dict) -> list[str]:
    cols = [c.strip() for c in row.get("required_fields", "").split(";") if c.strip()]
    if row.get("value_field") and row["value_field"] not in cols:
        cols.append(row["value_field"])
    return cols


def _shape_of(features: list[dict]) -> str:
    points = sum(1 for f in features if f["geometry"]["type"] in GEOMS["Point"])
    return "Point" if points > len(features) / 2 else "Polygon"


def check(row: dict, root: Path, drive) -> tuple[dict | None, list[str], list[str]]:
    """Read and check one layer. Returns (GeoJSON or None, problems, notes for the Check result column)."""
    lid, problems = row["id"], []
    status, kind = row.get("status", "").lower(), row.get("kind", "").lower()
    if status not in STATUSES:
        return None, [f"Layer '{lid}': status must be real, synthetic, inferred or needed (not '{row.get('status')}')."], []
    if kind not in KINDS:
        problems.append(f"Layer '{lid}': kind should be zones, points, grid, boundaries or gap (not '{row.get('kind')}').")
    if status == "missing":
        return None, problems, []
    if not row.get("source"):
        return None, [f"Layer '{lid}': no Source. Paste a download link, drive:<file name>, or set Status to needed."], []
    try:
        features, notes = layer_sources.load(row, root, drive)
    except layer_sources.SourceError as e:
        return None, [f"Layer '{lid}': {e}"], []
    except Exception as e:                         # an unreadable file: report it, never stop the map
        return None, [f"Layer '{lid}': couldn't read the data ({type(e).__name__}: {e})."], []
    if not features:
        return None, [f"Layer '{lid}': no features" + (" left after Keep only." if row.get("keep_only") else ".")], notes
    problems += [f"Layer '{lid}': {n}" for n in notes if n.startswith("Rename columns")]
    notes = [n for n in notes if not n.startswith("Rename columns")]

    geom = row.get("geometry") or _shape_of(features)
    row["geometry"] = geom
    keep = [f for f in features if (f.get("geometry") or {}).get("type") in GEOMS.get(geom, ())]
    if len(keep) < len(features):
        problems.append(f"Layer '{lid}': {len(features) - len(keep)} feature(s) are not {geom.lower()}s and were left out.")
    for col in _required_columns(row):
        empty = sum(1 for f in keep if (f.get("properties") or {}).get(col) in (None, ""))
        if empty:
            problems.append(f"Layer '{lid}': column '{col}' is empty or missing in {empty} feature(s).")
    if status == "real" and any((f.get("properties") or {}).get("synthetic") is True for f in keep):
        problems.append(f"Layer '{lid}' is marked real but its features still say synthetic: true.")

    all_columns = [k for k in (keep[0].get("properties") or {}) if k != "synthetic"] if keep else []
    notes.append(f"columns: {', '.join(all_columns[:14])}" if all_columns else "no columns")
    if row.get("value_field") and keep:
        notes.append(value_range(keep, row["value_field"]))

    # Which columns go public: the listed ones, or everything except what looks like personal information.
    listed = [c.strip() for c in row.get("show_columns", "").split(";") if c.strip()]
    if listed:
        lower = {c.casefold() for c in listed + _required_columns(row)}
        public = [c for c in all_columns if c.casefold() in lower]
        missing = [c for c in listed if c.casefold() not in {a.casefold() for a in all_columns}]
        if missing:
            problems.append(f"Layer '{lid}': Columns to show names columns the data doesn't have: {', '.join(missing)}.")
    else:
        held = [c for c in all_columns if PERSONAL.search(c)]
        public = [c for c in all_columns if c not in held]
        if held:
            notes.append(f"not published (may be personal information): {', '.join(held)}")

    light = len(keep) > BIG_LAYER
    if light:
        notes.append(f"shapes simplified to about 5 m because the layer is large")
    # The Status column, not the file, decides whether a layer is synthetic; the map labels it from this flag.
    out = []
    for f in keep:
        props = f.get("properties") or {}
        out.append({"type": "Feature", "geometry": lighten(f["geometry"]) if light else f["geometry"],
                    "properties": {**{c: props.get(c) for c in public}, "synthetic": status == "synthetic"}})
    return {"type": "FeatureCollection", "features": out}, problems, notes


# ---------- spatial join ----------
def summarize(row: dict, features: list[dict]) -> str:
    """One line describing the features near a place, e.g. '12 high, 3 low' or 'max 2.4 ppm (5 samples)'."""
    field, unit = row.get("value_field"), row.get("unit", "")
    color_kind, stops = parse_colors(row.get("colors", ""))
    if row.get("kind") == "gap":
        return (features[0]["properties"].get("reason") or "No public data") if features else ""
    if row.get("kind") == "boundaries":               # the names of the areas the place is in
        names = [str(f["properties"].get(field) or f["properties"].get("shapeName") or f["properties"].get("name") or "")
                 for f in features]
        return ", ".join(n for n in names if n)[:120] or f"{len(features)} area(s)"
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
            reach = radius if row.get("kind") != "boundaries" else 0     # a boundary counts only if inside it
            distances = [(nearest_km(f["geometry"], lon, lat), f) for f in data["features"]] if reach else []
            near = [f for d, f in distances if d <= reach]
            if not inside and not near:
                continue
            features = near or inside          # for a region: everything within reach, not just one cell
            hits.append({"layer": row["id"], "title": row["title"], "status": row["status"].lower(),
                         "match": "within" if inside else "near",
                         "km": None if inside else round(min(d for d, _ in distances if d <= reach), 1),
                         "features": len(features), "summary": summarize(row, features)})
        if hits:
            out[name] = hits
    return out


# ---------- everything ----------
def _manifest_entry(row: dict) -> dict:
    """What the map needs to know about a layer, whether or not it has data."""
    color_kind, stops = parse_colors(row.get("colors", ""))
    return {"id": row["id"], "title": row["title"], "status": row.get("status", "").lower(),
            "kind": row.get("kind", "").lower(),
            "geometry": row.get("geometry") or ("Point" if row.get("kind", "").lower() == "points" else "Polygon"),
            "value_field": row.get("value_field") or None, "unit": row.get("unit") or "",
            "color_kind": color_kind, "colors": stops,
            "show": row.get("show_at_start", "").lower() in ("yes", "y", "true", "1"),
            "required_fields": [c.strip() for c in row.get("required_fields", "").split(";") if c.strip()],
            "real_source": row.get("real_source", ""), "what_to_get": row.get("what_to_get", ""),
            "licence": row.get("licence", ""), "file": None, "features": 0, "bbox": None, "labels": []}


def build(root: Path, sites: dict, sheet_rows: list[dict] | None = None, drive=None):
    """Returns (files for site/data/layers/, manifest for layers.json, areas per place, warnings,
    results per sheet row for the Layers tab's Check result column)."""
    files, manifest, usable, warnings, results = {}, [], [], [], {}
    today = date.today().isoformat()
    for row in load_catalog(sheet_rows, root / "layers" / "layers.csv"):
        data, problems, notes = check(row, root, drive)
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
        if row.get("_row"):
            if data is None and entry["status"] == "error":
                head = "FIX: " + " ".join(p.split(": ", 1)[-1] for p in problems)
            elif data is None:
                head = "Needed: no data yet"
            else:
                n = len(data["features"])
                head = f"OK: {n} feature{'' if n == 1 else 's'} on the map" + (
                    ". Check: " + " ".join(p.split(": ", 1)[-1] for p in problems) if problems else "")
            results[row["_row"]] = f"{head} ({'; '.join(notes)}) · {today}" if notes else f"{head} · {today}"
    counts = {s: sum(1 for m in manifest if m["status"] == s) for s in ("real", "inferred", "synthetic", "missing", "error")}
    return files, {"layers": manifest, "counts": counts}, join(sites, usable), warnings, results
