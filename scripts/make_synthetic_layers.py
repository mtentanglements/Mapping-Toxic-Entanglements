#!/usr/bin/env python3
"""
make_synthetic_layers.py - write the SYNTHETIC placeholder area layers into layers/.

These files are fake. They exist so the whole platform (build, graph, map) can be built and
tested before the real spatial data is in hand, and so researchers can see exactly what each
real layer has to look like. Every feature carries "synthetic": true and the map labels it.

Each placeholder has the columns the real layer must have (see the Layers tab and the Metadata
tab). To replace one, change its row in the Layers tab: put the real data's link (or drive:<file>)
in Source and set Status to real. The placeholder file is then simply no longer used.

Run again any time (the output is the same every run):
  python scripts/make_synthetic_layers.py
It never overwrites a file in layers/ that isn't a synthetic placeholder.
"""
from __future__ import annotations

import json
import math
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAYERS = ROOT / "layers"
NOTE = "SYNTHETIC placeholder: invented values and shapes, not real data."

# Rough island outlines (lon, lat), only used to keep fake cells on land.
MARTINIQUE = [(-61.18, 14.875), (-61.11, 14.875), (-61.06, 14.84), (-61.00, 14.80), (-60.94, 14.75),
              (-60.89, 14.71), (-60.82, 14.66), (-60.83, 14.58), (-60.86, 14.47), (-60.83, 14.42),
              (-60.87, 14.39), (-60.93, 14.46), (-61.00, 14.47), (-61.08, 14.47), (-61.09, 14.53),
              (-61.05, 14.58), (-61.08, 14.62), (-61.17, 14.66), (-61.21, 14.74), (-61.23, 14.81)]
BASSE_TERRE = [(-61.79, 16.33), (-61.70, 16.34), (-61.60, 16.27), (-61.59, 16.18), (-61.55, 16.08),
               (-61.57, 16.00), (-61.63, 15.95), (-61.71, 15.99), (-61.76, 16.07), (-61.79, 16.19)]
# Stations down the James River, Hopewell to Hampton Roads (lon, lat)
JAMES = [(-77.27, 37.305), (-77.20, 37.31), (-77.12, 37.30), (-77.03, 37.26), (-76.93, 37.24),
         (-76.80, 37.21), (-76.70, 37.17), (-76.64, 37.10), (-76.58, 37.04), (-76.49, 36.99),
         (-76.42, 36.97)]
MOUNGO = [(9.48, 4.42), (9.84, 4.40), (9.88, 4.82), (9.62, 4.88), (9.46, 4.64), (9.48, 4.42)]


def inside(lon, lat, ring):
    hit = False
    for i in range(len(ring)):
        (x1, y1), (x2, y2) = ring[i], ring[i - 1]
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def cell(lon, lat, size):
    h = size / 2
    return [[[round(lon - h, 5), round(lat - h, 5)], [round(lon + h, 5), round(lat - h, 5)],
             [round(lon + h, 5), round(lat + h, 5)], [round(lon - h, 5), round(lat + h, 5)],
             [round(lon - h, 5), round(lat - h, 5)]]]


def field(rng, centres):
    """A smooth made-up surface: a few bumps, so neighbouring cells look alike."""
    def f(lon, lat):
        return sum(w * math.exp(-((lon - x) ** 2 + (lat - y) ** 2) / (2 * s * s)) for x, y, w, s in centres)
    return f


def fc(features, layer_id, title):
    return {"type": "FeatureCollection", "name": layer_id,
            "metadata": {"layer": layer_id, "title": title, "synthetic": True, "note": NOTE},
            "features": features}


def grid_cells(ring, west, east, south, north, size):
    """Centres of square cells of `size` degrees inside a box, keeping only those on land."""
    lat = south
    while lat <= north:
        lon = west
        while lon <= east:
            if inside(lon, lat, ring):
                yield lon, lat
            lon += size
        lat += size


# The banana belt where the fake soil cells go, with a few "hot spots" (lon, lat, strength, spread).
# (Guadeloupe uses the real DEAL Guadeloupe zones, so it has no placeholder.)
SOIL_BELTS = [
    {"island": "Martinique", "ring": MARTINIQUE, "box": (-61.16, -60.96, 14.66, 14.87),
     "hot_spots": [(-61.08, 14.80, 1.0, 0.04), (-61.02, 14.73, 0.8, 0.035), (-61.12, 14.70, 0.5, 0.03)]},
]


def soil_level(value):
    return "high" if value > 0.7 else "medium" if value > 0.4 else "low" if value > 0.15 else "not detected"


def martinique_soil(rng):
    """Chlordecone in soil: one cell per ~1.3 km, class high / medium / low / not detected."""
    feats, size = [], 0.012
    for belt in SOIL_BELTS:
        surface = field(rng, belt["hot_spots"])
        for lon, lat in grid_cells(belt["ring"], *belt["box"], size):
            if rng.random() <= 0.12:          # leave some gaps, like a real survey
                continue
            value = surface(lon, lat) + rng.uniform(-0.15, 0.15)
            feats.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": cell(lon, lat, size)},
                          "properties": {"zone_id": f"SYN-SOIL-{len(feats) + 1:04d}", "island": belt["island"],
                                         "level": soil_level(value),
                                         "survey_year": rng.choice([2008, 2010, 2014, 2019]),
                                         "source": "SYNTHETIC", "synthetic": True}})
    return fc(feats, "martinique_soil", "Chlordecone in soil, Martinique")


def james_river(rng):
    """Kepone sampling stations: sediment and fish, values falling downstream."""
    feats = []
    for i, (lon, lat) in enumerate(JAMES):
        for matrix, base in (("sediment", 2.4), ("fish", 0.9)):
            v = base * math.exp(-i / 4.5) * rng.uniform(0.7, 1.3)
            feats.append({"type": "Feature",
                          "geometry": {"type": "Point", "coordinates": [round(lon + rng.uniform(-0.01, 0.01), 4),
                                                                       round(lat + rng.uniform(-0.008, 0.008), 4)]},
                          "properties": {"station_id": f"SYN-JR-{i + 1:02d}{matrix[0].upper()}", "matrix": matrix,
                                         "kepone_ppm": round(v, 3), "sample_year": rng.choice([1976, 1981, 1988, 2009]),
                                         "source": "SYNTHETIC", "synthetic": True}})
    return fc(feats, "james_river_kepone", "Kepone sampling, James River")


def port_la_nouvelle(rng):
    lon, lat, w, h = 3.055, 43.014, 0.006, 0.004
    ring = [[lon - w, lat - h], [lon + w, lat - h], [lon + w * 1.2, lat + h], [lon - w * 0.8, lat + h * 1.3], [lon - w, lat - h]]
    return fc([{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]},
                "properties": {"site_id": "SYN-PLN-01", "name": "Former Curlone formulation site (study area)",
                               "status": "under investigation", "source": "SYNTHETIC", "synthetic": True}}],
              "port_la_nouvelle_site", "Former formulation site, Port-la-Nouvelle")


def cameroon_gap(rng):
    """Not invented data: an outline the project drew around an area with no public data."""
    data = fc([{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[list(p) for p in MOUNGO]]},
                "properties": {"area_id": "GAP-CM-MOUNGO", "name": "Moungo banana zone (Njombé-Penja, Mbanga, Loum)",
                               "reason": "No public chlordecone soil or water data found (see MTE-CM-110).",
                               "source": "Outline drawn by the project around the places in Página1"}}],
              "cameroon_gap", "No public contamination data: Moungo, Cameroon")
    data["metadata"].update(synthetic=False, note="Outline drawn by the project; the gap itself is real.")
    return data


MAKERS = {"martinique_soil": martinique_soil, "james_river_kepone": james_river,
          "port_la_nouvelle_site": port_la_nouvelle,
          "cameroon_gap": cameroon_gap}


def is_placeholder(path: Path) -> bool:
    """True if the file is missing or was written by this script."""
    if not path.exists():
        return True
    try:
        meta = json.loads(path.read_text(encoding="utf-8")).get("metadata", {})
    except ValueError:
        return False
    return "SYNTHETIC" in meta.get("note", "") or meta.get("synthetic") is True or "drawn by the project" in meta.get("note", "")


def main() -> None:
    for layer_id, maker in MAKERS.items():
        path = LAYERS / f"{layer_id}.geojson"
        if not is_placeholder(path):
            print(f"skip {path.name}: it isn't a placeholder (real data is never overwritten)")
            continue
        data = maker(random.Random(layer_id))            # same output every run
        path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"wrote layers/{path.name}: {len(data['features'])} features")


if __name__ == "__main__":
    main()
