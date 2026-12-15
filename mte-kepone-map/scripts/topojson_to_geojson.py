"""
topojson_to_geojson.py - turn a TopoJSON object (world-atlas land or countries) into GeoJSON.

Used once per build for the backup basemap. Plain Python, no packages.
"""
from __future__ import annotations


def convert(topo: dict, name: str) -> dict:
    tf = topo.get("transform")
    sx, sy = (tf["scale"] if tf else (1, 1))
    tx, ty = (tf["translate"] if tf else (0, 0))
    arcs = []
    for arc in topo["arcs"]:
        x = y = 0
        pts = []
        for p in arc:
            if tf:
                x, y = x + p[0], y + p[1]
                pts.append([round(x * sx + tx, 3), round(y * sy + ty, 3)])
            else:
                pts.append([p[0], p[1]])
        arcs.append(pts)

    def ring(idx: list[int]) -> list:
        out = []
        for i in idx:
            pts = arcs[i] if i >= 0 else arcs[~i][::-1]
            out.extend(pts if not out else pts[1:])
        return out

    def fix(rings: list) -> list | None:
        """Flat maps can't draw a ring that jumps across the date line: move its western part
        east by 360 degrees so it stays in one piece. Antarctica is left out (not needed here)."""
        outer = rings[0]
        if not outer or min(p[1] for p in outer) < -60:
            return None
        def unwrap(r):   # keep each step under 180 degrees, so the ring never jumps across the map
            out, prev = [], None
            for x, y in r:
                if prev is not None:
                    while x - prev > 180:
                        x -= 360
                    while prev - x > 180:
                        x += 360
                out.append([round(x, 3), y])
                prev = x
            return out
        rings = [unwrap(r) for r in rings]
        mid = sum(p[0] for p in rings[0]) / len(rings[0])
        k = round(mid / 360)          # bring the ring's middle back between -180 and 180
        return [[[round(x - 360 * k, 3), y] for x, y in r] for r in rings] if k else rings

    def geom(g: dict) -> dict | None:
        t = g.get("type")
        polys = [g["arcs"]] if t == "Polygon" else g["arcs"] if t == "MultiPolygon" else []
        out = [f for f in (fix([ring(r) for r in p]) for p in polys) if f]
        return {"type": "MultiPolygon", "coordinates": out} if out else None

    obj = topo["objects"][name]
    parts = obj["geometries"] if obj.get("type") == "GeometryCollection" else [obj]
    feats = []
    for g in parts:
        gg = geom(g)
        if gg:
            feats.append({"type": "Feature", "geometry": gg,
                          "properties": {"name": (g.get("properties") or {}).get("name", "")}})
    return {"type": "FeatureCollection", "features": feats}
