"""
map_files.py - turn records into the public map files.

  documents.json       public fields of every publishable record
  sites.geojson        one point per place, with record counts and year range
  connections.geojson  one line per pair of places that appear in the same record
  pathways.geojson     one arrow per leg in the Relationships tab (typed, directed, dated)
  meta.json            when it was built, counts, year range
  layers.json          the area layers: which exist, which are synthetic placeholders, which are
                       still needed and where to get them (the layer files go in data/layers/)

Each place in sites.geojson also lists the area layers it falls inside or near ("areas").

Only whitelisted fields are published. Never published: notes, entered_by, contains_pii, and any
record marked as containing personal information. A PDF is linked only when its rights are
'public domain' or 'permission granted' AND the file is in the repository's files/ folder.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from itertools import combinations

from places import public_point

PRECISION = {4: "year", 7: "month", 10: "day"}
HOSTABLE = {"public domain", "permission granted"}
PUBLIC_FIELDS = ["id", "title", "language", "date", "end_date", "date_precision", "date_certainty",
                 "start_year", "end_year", "passages", "register", "description", "chlordecone_finding",
                 "link"]
FORBIDDEN = {"internal_notes", "notes", "entered_by", "contains_pii", "needs_scrub", "found_by", "reviewed_by"}
PATH_FIELDS = ["id", "route", "type", "from", "to", "actors", "start", "end", "start_year", "end_year",
               "evidence", "record_ids", "description", "what_moved"]


def build_record(row: dict, place_info) -> dict:
    """One converted sheet row -> the parameters for the graph (and the map)."""
    date, end = row["date"], row.get("end_date", "")
    passages = [p for p in (row.get("passage"), row.get("passage_2")) if p]
    props = {
        "title": row["title"], "language": row["language"], "date": date, "end_date": end or None,
        "date_precision": PRECISION[len(date)], "date_certainty": row["date_certainty"],
        "start_year": int(date[:4]), "end_year": int(end[:4]) if end else None,
        "passages": passages, "register": row["register"], "description": row["description"],
        "chlordecone_finding": row.get("chlordecone_finding") or None,
        "contains_pii": row["contains_pii"], "needs_scrub": row["contains_pii"] in ("yes", "unsure"),
        "file_type": row["file_type"], "link": row.get("link") or None,
        "file_name": row.get("file_name") or None, "rights": row["rights"],
        "internal_notes": row.get("notes") or None,      # stays in the graph, never published
        "entered_by": row.get("entered_by") or None, "review_status": "approved",
    }
    sites, seen = [], set()
    for role, col in (("primary", "node_1"), ("secondary", "node_2"), ("secondary", "node_3")):
        if row.get(col):
            info = place_info(row[col])          # follows 'Same as', so Brasil -> Brazil
            if info["name"] not in seen:
                seen.add(info["name"])
                sites.append({"role": role, **info})
    is_regulation = "Regulation" in passages and row["register"] == "Regulatory records"
    return {"id": row["id"], "props": props, "creator": row["creator"], "sites": sites,
            "regulation": is_regulation, "jurisdiction": sites[0]["name"]}


def public_doc(d: dict, creator: str, sites: list[dict], is_regulation: bool, files: set[str]) -> dict:
    out = {k: d.get(k) for k in PUBLIC_FIELDS}
    out["creator"] = creator
    order = {"primary": 0, "secondary": 1}
    out["sites"] = [s["name"] for s in sorted(sites, key=lambda s: order.get(s.get("role"), 2)) if s.get("name")]
    out["is_regulation"] = bool(is_regulation)
    out["pdf"], out["pdf_pending"] = None, False
    name = d.get("file_name")
    if "pdf" in (d.get("file_type") or "") and name:
        if d.get("rights") in HOSTABLE and name in files:
            out["pdf"] = f"files/{name}"
        else:
            out["pdf_pending"] = True
    return out


def docs_from_records(records: list[dict], files: set[str]) -> tuple[list[dict], dict]:
    """Map input straight from the sheet (used when the graph can't be reached)."""
    docs, sites = [], {}
    for rec in records:
        if rec["props"]["needs_scrub"]:
            continue
        for s in rec["sites"]:
            sites[s["name"]] = s
        docs.append(public_doc({**rec["props"], "id": rec["id"]}, rec["creator"], rec["sites"],
                               rec["regulation"], files))
    return docs, sites


def docs_from_graph(rows: list[dict], files: set[str]) -> list[dict]:
    return [public_doc(r["doc"], r["creator"], r["sites"], r["is_regulation"], files) for r in rows]


def _point(lat_lon) -> dict:
    return {"type": "Point", "coordinates": [lat_lon[1], lat_lon[0]]}


def _line(a, b) -> dict:
    return {"type": "LineString", "coordinates": [[a[1], a[0]], [b[1], b[0]]]}


def _collection(features: list[dict]) -> dict:
    return {"type": "FeatureCollection", "features": features}


def _year_span(docs: list[dict]) -> tuple[int, int]:
    years = [d["start_year"] for d in docs] + [d["end_year"] for d in docs if d.get("end_year")]
    return min(years), max(years)


def build_pathways(legs: list[dict]) -> dict:
    """Relationship legs (with from_site/to_site attached) -> GeoJSON lines drawn From -> To."""
    features = []
    for leg in legs:
        a, b = public_point(leg["from_site"]), public_point(leg["to_site"])
        if a is None or b is None:
            continue
        props = {k: leg.get(k) for k in PATH_FIELDS}
        props["from"], props["to"] = leg["from_site"]["name"], leg["to_site"]["name"]
        features.append({"type": "Feature", "geometry": _line(a, b), "properties": props})
    features.sort(key=lambda f: (f["properties"]["route"] or "~", f["properties"]["start"], f["properties"]["id"]))
    return _collection(features)


def build_sites(docs: list[dict], sites: dict, points: dict, areas: dict) -> dict:
    """One point per place, with its records, years and the area layers it falls in or near."""
    by_place = defaultdict(list)
    for d in docs:
        for name in d["sites"]:
            by_place[name].append(d)
    features = []
    for name, ds in sorted(by_place.items()):
        if points.get(name) is None:
            continue          # a place with no single point is listed on records, not drawn as a dot
        first, last = _year_span(ds)
        features.append({"type": "Feature", "geometry": _point(points[name]), "properties": {
            "name": name, "site_type": sites[name].get("site_type"), "doc_count": len(ds),
            "doc_ids": [d["id"] for d in ds], "first_year": first, "last_year": last,
            "precision": sites[name].get("site_type"), "areas": areas.get(name, [])}})
    return _collection(features)


def build_connections(docs: list[dict], points: dict) -> dict:
    """One undirected line per pair of places named in the same record."""
    by_pair = defaultdict(list)
    for d in docs:
        for pair in combinations(sorted(set(d["sites"])), 2):
            by_pair[pair].append(d)
    features = []
    for (a, b), ds in sorted(by_pair.items()):
        if points.get(a) is None or points.get(b) is None:
            continue
        first, last = _year_span(ds)
        features.append({"type": "Feature", "geometry": _line(points[a], points[b]), "properties": {
            "from": a, "to": b, "doc_count": len(ds), "doc_ids": [d["id"] for d in ds],
            "first_year": first, "last_year": last}})
    return _collection(features)


def build_outputs(docs: list[dict], sites: dict, legs: list[dict] | None = None,
                  areas: dict | None = None, layer_meta: dict | None = None) -> dict:
    """Every file in site/data/, by name."""
    points = {name: public_point(info) for name, info in sites.items()}
    site_fc = build_sites(docs, sites, points, areas or {})
    conn_fc = build_connections(docs, points)
    path_fc = build_pathways(legs or [])
    layer_meta = layer_meta or {"layers": [], "counts": {}}

    years = [d["start_year"] for d in docs] + [d["end_year"] for d in docs if d.get("end_year")]
    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "documents": len(docs), "sites": len(site_fc["features"]), "connections": len(conn_fc["features"]),
        "year_min": min(years) if years else None, "year_max": max(years) if years else None,
        "pathways": len(path_fc["features"]),
        "synthetic_layers": layer_meta.get("counts", {}).get("synthetic", 0),
        "routes": sorted({f["properties"]["route"] for f in path_fc["features"] if f["properties"]["route"]}),
    }
    return {"documents.json": sorted(docs, key=lambda d: d["date"]),
            "sites.geojson": site_fc,
            "connections.geojson": conn_fc,
            "pathways.geojson": path_fc,
            "layers.json": layer_meta,
            "meta.json": meta}


def safety_check(outputs: dict) -> None:
    """Last line of defence: stop the run if any private field would be published."""
    text = json.dumps(outputs)
    for k in FORBIDDEN:
        if f'"{k}"' in text:
            raise SystemExit(f"SAFETY CHECK FAILED: field '{k}' would be published. Nothing was published.")
