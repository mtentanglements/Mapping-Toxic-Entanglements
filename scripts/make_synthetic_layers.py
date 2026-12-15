#!/usr/bin/env python3
"""
make_synthetic_layers.py - write the SYNTHETIC placeholder area layers into layers/.

These files are fake. They exist so the whole platform (build, graph, map) can be built and
tested before the real spatial data is in hand, and so researchers can see exactly what each
real layer has to look like. Every feature carries "synthetic": true and the map labels it.

Each placeholder has the same file name, geometry type and columns that the real layer must
have (see layers/layers.csv and layers/README.md). To replace one: prepare the real layer in
QGIS, export it as GeoJSON (EPSG:4326) with the same columns, save it over the placeholder,
and change its row in layers.csv from "synthetic" to "real".

Run again any time (the output is the same every run):
  python scripts/make_synthetic_layers.py
It only writes layers whose status in layers.csv is still "synthetic", so it never overwrites
real data.
"""
from __future__ import annotations

import csv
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


# Banana belts where the fake soil cells go, with a few "hot spots" (lon, lat, strength, spread).
SOIL_BELTS = [
    {"island": "Martinique", "ring": MARTINIQUE, "box": (-61.16, -60.96, 14.66, 14.87),
     "hot_spots": [(-61.08, 14.80, 1.0, 0.04), (-61.02, 14.73, 0.8, 0.035), (-61.12, 14.70, 0.5, 0.03)]},
    {"island": "Guadeloupe", "ring": BASSE_TERRE, "box": (-61.70, -61.56, 15.97, 16.14),
     "hot_spots": [(-61.60, 16.05, 1.0, 0.035), (-61.65, 15.99, 0.7, 0.03)]},
]


def soil_level(value):
    return "high" if value > 0.7 else "medium" if value > 0.4 else "low" if value > 0.15 else "not detected"


def antilles_soil(rng):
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
    return fc(feats, "antilles_soil", "Chlordecone in soil, Guadeloupe and Martinique")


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


def martinique_population(rng):
    """People per ~1 km cell (the real INSEE grid is 200 m)."""
    feats, size = [], 0.009
    towns = [(-61.07, 14.61, 2600, 0.025), (-61.00, 14.62, 1400, 0.025), (-60.98, 14.78, 700, 0.02),
             (-61.06, 14.84, 500, 0.02), (-60.88, 14.47, 450, 0.02)]
    surface = field(rng, towns)
    for lon, lat in grid_cells(MARTINIQUE, -61.23, -60.81, 14.39, 14.88, size):
        pop = int(max(0, surface(lon, lat) + rng.uniform(10, 180)))
        feats.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": cell(lon, lat, size)},
                      "properties": {"cell_id": f"SYN-POP-{len(feats) + 1:04d}", "population": pop,
                                     "year": 2019, "source": "SYNTHETIC", "synthetic": True}})
    return fc(feats, "martinique_population", "Population, Martinique")


def cameroon_gap(rng):
    return fc([{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[list(p) for p in MOUNGO]]},
                "properties": {"area_id": "GAP-CM-MOUNGO", "name": "Moungo banana zone (Njombé-Penja, Mbanga, Loum)",
                               "reason": "No public chlordecone soil or water data found (see MTE-CM-110).",
                               "source": "Outline drawn by hand around the places in Página1", "synthetic": True}}],
              "cameroon_gap", "No public contamination data: Moungo, Cameroon")


MAKERS = {"antilles_soil": antilles_soil, "james_river_kepone": james_river,
          "port_la_nouvelle_site": port_la_nouvelle, "martinique_population": martinique_population,
          "cameroon_gap": cameroon_gap}


def main() -> None:
    with (LAYERS / "layers.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        maker = MAKERS.get(row["id"])
        if not maker:
            continue
        if row["status"].strip().lower() != "synthetic":
            print(f"skip {row['id']}: status is '{row['status']}', not synthetic (real data is never overwritten)")
            continue
        rng = random.Random(row["id"])            # same output every run
        data = maker(rng)
        path = LAYERS / row["file"]
        path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"wrote {path.relative_to(ROOT)}: {len(data['features'])} synthetic features")


if __name__ == "__main__":
    main()
