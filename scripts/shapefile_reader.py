"""
shapefile_reader.py - read an ESRI shapefile (.shp + .dbf) into GeoJSON features. Plain Python.

Handles points, multipoints and polygons (and their Z/M variants, whose extra values are ignored).
Lines are read too, but the map's area layers only draw points and polygons.
"""
from __future__ import annotations

import struct

POINT, POLYLINE, POLYGON, MULTIPOINT = 1, 3, 5, 8
SHAPE_KIND = {1: POINT, 11: POINT, 21: POINT, 3: POLYLINE, 13: POLYLINE, 23: POLYLINE,
              5: POLYGON, 15: POLYGON, 25: POLYGON, 8: MULTIPOINT, 18: MULTIPOINT, 28: MULTIPOINT}


def _signed_area(ring) -> float:
    return sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1])) / 2


def _polygon_geometry(rings: list) -> dict:
    """Shapefile rings: outer rings run clockwise, holes counter-clockwise; a hole follows its outer ring."""
    polygons = []
    for ring in rings:
        if _signed_area(ring) <= 0 or not polygons:      # clockwise (or the first ring): a new polygon
            polygons.append([ring])
        else:
            polygons[-1].append(ring)
    if len(polygons) == 1:
        return {"type": "Polygon", "coordinates": polygons[0]}
    return {"type": "MultiPolygon", "coordinates": polygons}


def read_shp(data: bytes) -> list[dict | None]:
    """Geometries in file order (None for empty shapes)."""
    geoms, pos = [], 100                                  # the file header is 100 bytes
    while pos + 8 <= len(data):
        _, length = struct.unpack(">ii", data[pos:pos + 8])
        content = data[pos + 8: pos + 8 + length * 2]
        pos += 8 + length * 2
        shape_type = struct.unpack("<i", content[:4])[0] if content else 0
        kind = SHAPE_KIND.get(shape_type)
        if kind is None:
            geoms.append(None)
            continue
        if kind == POINT:
            x, y = struct.unpack("<dd", content[4:20])
            geoms.append({"type": "Point", "coordinates": [x, y]})
            continue
        if kind == MULTIPOINT:
            n = struct.unpack("<i", content[36:40])[0]
            pts = [list(struct.unpack("<dd", content[40 + 16 * i: 56 + 16 * i])) for i in range(n)]
            geoms.append({"type": "MultiPoint", "coordinates": pts})
            continue
        n_parts, n_points = struct.unpack("<ii", content[36:44])
        parts = list(struct.unpack(f"<{n_parts}i", content[44:44 + 4 * n_parts]))
        start = 44 + 4 * n_parts
        pts = [list(struct.unpack("<dd", content[start + 16 * i: start + 16 * i + 16])) for i in range(n_points)]
        rings = [pts[a:b] for a, b in zip(parts, parts[1:] + [n_points])]
        if kind == POLYGON:
            geoms.append(_polygon_geometry(rings))
        else:
            geoms.append({"type": "MultiLineString", "coordinates": rings})
    return geoms


def read_dbf(data: bytes, encoding: str = "utf-8") -> list[dict]:
    """Attribute rows (dicts) in file order. Numbers become numbers; deleted rows are skipped as None."""
    n_records, header_len, record_len = struct.unpack("<IHH", data[4:12])
    fields, pos = [], 32
    while data[pos] != 0x0D:
        name = data[pos:pos + 11].split(b"\x00")[0].decode("ascii", "replace").strip()
        ftype, size, decimals = chr(data[pos + 11]), data[pos + 16], data[pos + 17]
        fields.append((name, ftype, size, decimals))
        pos += 32
    rows = []
    for i in range(n_records):
        rec = data[header_len + i * record_len: header_len + (i + 1) * record_len]
        if not rec or rec[:1] == b"*":
            rows.append(None)
            continue
        row, offset = {}, 1
        for name, ftype, size, decimals in fields:
            raw = rec[offset: offset + size]
            offset += size
            try:
                text = raw.decode(encoding).strip()
            except UnicodeDecodeError:
                text = raw.decode("latin-1").strip()
            if ftype in "NF" and text:
                try:
                    num = float(text)
                    row[name] = int(num) if num.is_integer() and decimals == 0 else num
                except ValueError:
                    row[name] = text
            else:
                row[name] = text or None
        rows.append(row)
    return rows


def to_features(shp: bytes, dbf: bytes | None, encoding: str = "utf-8") -> list[dict]:
    geoms = read_shp(shp)
    rows = read_dbf(dbf, encoding) if dbf else [{} for _ in geoms]
    feats = []
    for geom, props in zip(geoms, rows):
        if geom is not None and props is not None:
            feats.append({"type": "Feature", "geometry": geom, "properties": props})
    return feats
