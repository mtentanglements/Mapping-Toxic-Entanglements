"""
layer_sources.py - turn a row of the Layers tab into map features, whatever the source looks like.

Source (the "Source" column) can be:
  a download link            https://...  (a file, a zip, or a data.gouv.fr dataset page)
  a file in the Drive folder drive:My file.zip  (the shared "MTE layers" folder, see config.json)
  a file in the repository   layers/antilles_soil.geojson  (used by the synthetic placeholders)
  several of these           separated by " | "; their features are put together (e.g. one link per country)
Add "#name.csv" after a link to pick one file inside a zip.

File formats: GeoJSON, zipped shapefile, GeoPackage, CSV (with latitude/longitude columns, or INSEE
grid-cell IDs such as CRS3035RES200mN2029800E4252400), KML (e.g. from Google My Maps).
Coordinates in any system are converted to longitude/latitude (see projections.py).

"Keep only" filters features while reading (needed for big national files):
  island = Martinique     code != 0     idcar_200m starts with CRS5490     name contains Penja     ind > 0
  several conditions joined by " and ".
"Rename columns" gives source columns the names the map expects:  level = NIVEAU; year = ANNEE
"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import struct
import tempfile
import urllib.parse
import time
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import projections
import shapefile_reader

MAX_DOWNLOAD = 800 * 1024 * 1024
USER_AGENT = "MTE-kepone-map/1.0 (+https://github.com)"
INSEE_CELL = re.compile(r"^CRS(\d+)RES(\d+)mN(\d+)E(\d+)$")
LAT_NAMES = ("latitude", "lat", "y_wgs84", "lat_dd")
LON_NAMES = ("longitude", "lon", "lng", "long", "x_wgs84", "lon_dd")


class SourceError(Exception):
    """A problem a researcher can fix in the Layers tab; the message says how."""


# ---------- filters and renames ----------
def _col(props: dict, name: str):
    """A column's value, ignoring capitals and spaces in the column name."""
    key = name.strip().casefold()
    for k, v in props.items():
        if str(k).strip().casefold() == key:
            return v
    return None


CONDITION = re.compile(r"^\s*(.+?)\s*(!=|>=|<=|=|>|<|\bstarts with\b|\bcontains\b)\s*(.+?)\s*$", re.I)


def parse_keep_only(text: str):
    """'island = Martinique and ind > 0' -> a test function on a feature's properties (or None)."""
    if not text or not text.strip():
        return None
    tests = []
    for part in re.split(r"\s+and\s+|;", text.strip(), flags=re.I):
        m = CONDITION.match(part)
        if not m:
            raise SourceError(f"Keep only: can't read '{part}'. Write it like 'island = Martinique' or 'ind > 0'.")
        col, op, value = m.group(1), m.group(2).lower(), m.group(3).strip().strip("'\"")
        tests.append((col, op, value))

    def test(props):
        for col, op, value in tests:
            v = _col(props, col)
            sv = "" if v is None else str(v)
            if op in (">", "<", ">=", "<="):
                try:
                    a, b = float(sv), float(value)
                except ValueError:
                    return False
                if not {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]:
                    return False
            elif op == "=" and sv.casefold() != value.casefold():
                return False
            elif op == "!=" and sv.casefold() == value.casefold():
                return False
            elif op == "starts with" and not sv.casefold().startswith(value.casefold()):
                return False
            elif op == "contains" and value.casefold() not in sv.casefold():
                return False
        return True
    return test


def apply_renames(features: list[dict], text: str) -> list[str]:
    """Rename columns in place. Returns problems (source columns that don't exist)."""
    if not text or not text.strip():
        return []
    pairs = []
    for part in text.split(";"):
        if "=" not in part:
            continue
        new, old = (s.strip() for s in part.split("=", 1))
        pairs.append((new, old))
    if not features:
        return []
    columns = {str(k).casefold(): k for k in features[0]["properties"]}
    problems = [f"Rename columns: no column '{old}' in the data" for _, old in pairs if old.casefold() not in columns]
    for f in features:
        for new, old in pairs:
            real = columns.get(old.casefold())
            if real is not None and real in f["properties"]:
                f["properties"][new] = f["properties"].pop(real)
    return problems


# ---------- getting the bytes ----------
def _download(url: str, attempts: int = 3) -> bytes:
    """Some sites (insee.fr) drop long downloads now and then, so try a few times before giving up."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                data = r.read(MAX_DOWNLOAD + 1)
            break
        except Exception as e:
            if attempt == attempts:
                raise SourceError(f"couldn't download {url} after {attempts} tries ({e}). "
                                  "Check the link opens in a browser without signing in.")
            time.sleep(10 * attempt)
    if len(data) > MAX_DOWNLOAD:
        raise SourceError(f"{url} is larger than {MAX_DOWNLOAD // 2**20} MB.")
    return data


def _resolve_data_gouv(url: str, notes: list[str]) -> str:
    """A data.gouv.fr dataset page -> the link of its best file (GeoJSON, then shapefile, then CSV)."""
    m = re.search(r"data\.gouv\.fr/(?:[a-z]{2}/)?datasets/([^/?#]+)", url)
    if not m:
        return url
    meta = json.loads(_download(f"https://www.data.gouv.fr/api/1/datasets/{m.group(1)}/"))
    resources = meta.get("resources", [])
    for wanted in ("geojson", "shp", "zip", "gpkg", "csv"):
        for res in resources:
            fmt = (res.get("format") or "").lower()
            if wanted in fmt or res.get("url", "").lower().split("?")[0].endswith("." + wanted):
                notes.append(f"data.gouv.fr: used the file '{res.get('title') or res.get('url')}'")
                return res["url"]
    raise SourceError("the data.gouv.fr page has no GeoJSON, shapefile or CSV file. Paste a direct file link.")


def fetch(source: str, root: Path, drive, notes: list[str]) -> tuple[bytes, str]:
    """(file contents, file name) for one source."""
    source = source.strip()
    inner = ""
    if "#" in source and source.lower().startswith(("http", "drive:")):
        source, inner = source.rsplit("#", 1)
    if source.lower().startswith(("http://", "https://")):
        url = _resolve_data_gouv(source, notes)
        data = _download(url)
        if data[:1] == b"{":                         # an API answer that points to the real file (geoBoundaries)
            try:
                meta = json.loads(data)
                follow = meta.get("simplifiedGeometryGeoJSON") or meta.get("gjDownloadURL")
                if follow:
                    data, url = _download(follow), follow
            except (ValueError, AttributeError):
                pass
        name = urllib.parse.urlparse(url).path.rsplit("/", 1)[-1] or "download"
        return data, (name + "#" + inner) if inner else name
    if source.lower().startswith("drive:"):
        if drive is None:
            raise SourceError("this layer uses the Drive folder, but no drive_folder_id is set in config.json.")
        name = source[6:].strip()
        return drive(name), (name + "#" + inner) if inner else name
    path = root / source
    if not path.exists():
        raise SourceError(f"file {source} not found in the repository. For a Drive file write drive:{source}.")
    return path.read_bytes(), path.name


# ---------- reading formats ----------
def _from_geojson(data: bytes) -> tuple[list[dict], int | None]:
    obj = json.loads(data.decode("utf-8-sig"))
    if obj.get("type") == "Feature":
        obj = {"features": [obj]}
    crs = (((obj.get("crs") or {}).get("properties") or {}).get("name")) or ""
    epsg = projections.epsg_from_text(crs) if crs else None
    if epsg in (4326, None) and "CRS84" in crs.upper():
        epsg = 4326
    return [f for f in obj.get("features", []) if f.get("geometry")], epsg


def _from_csv(stream, keep, crs_hint: int | None) -> tuple[list[dict], int | None]:
    """stream: a text file object (or bytes). Read row by row, so big national files fit in memory."""
    if isinstance(stream, bytes):
        stream = io.StringIO(stream.decode("utf-8-sig", errors="replace"))
    sample = stream.read(5000)
    stream.seek(0)
    delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.DictReader(stream, delimiter=delimiter)
    header = [h for h in (reader.fieldnames or [])]
    low = {h.casefold().strip(): h for h in header}
    lat = next((low[n] for n in LAT_NAMES if n in low), None)
    lon = next((low[n] for n in LON_NAMES if n in low), None)
    cell_col = None
    feats, epsg = [], crs_hint
    for row in reader:
        if keep and not keep(row):
            continue
        if lat and lon:
            try:
                x, y = float(str(row[lon]).replace(",", ".")), float(str(row[lat]).replace(",", "."))
            except ValueError:
                continue
            props = {k: _number(v) for k, v in row.items() if k not in (lat, lon)}
            feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [x, y]}, "properties": props})
            continue
        if cell_col is None:                          # INSEE grid: square cells from their IDs
            cell_col = next((h for h in header if INSEE_CELL.match(str(row.get(h) or ""))), "")
            if not cell_col:
                raise SourceError("the CSV has no latitude/longitude columns (name them 'latitude' and 'longitude') "
                                  "and no INSEE grid-cell IDs.")
        m = INSEE_CELL.match(str(row.get(cell_col) or ""))
        if not m:
            continue
        epsg, size, north, east = (int(g) for g in m.groups())
        ring = [[east, north], [east + size, north], [east + size, north + size], [east, north + size], [east, north]]
        props = {k: _number(v) for k, v in row.items()}
        feats.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]}, "properties": props})
    if lat and lon:
        epsg = crs_hint or 4326
    return feats, epsg


def _number(v):
    if v is None:
        return None
    s = str(v).strip()
    try:
        n = float(s)
        return int(n) if n.is_integer() and "." not in s else n
    except ValueError:
        return s


def _wkb(buf: bytes, pos: int = 0):
    """Well-known binary geometry -> (GeoJSON geometry, next position)."""
    little = buf[pos] == 1
    e = "<" if little else ">"
    gtype = struct.unpack(e + "I", buf[pos + 1:pos + 5])[0]
    base, has_z, has_m = gtype % 1000, gtype // 1000 in (1, 3), gtype // 1000 in (2, 3)
    if gtype & 0x80000000:
        has_z, base = True, gtype & 0xFFFF
    dims = 2 + has_z + has_m
    pos += 5

    def point(p):
        vals = struct.unpack(e + "d" * dims, buf[p:p + 8 * dims])
        return [vals[0], vals[1]], p + 8 * dims

    def ring(p):
        n = struct.unpack(e + "I", buf[p:p + 4])[0]
        p += 4
        pts = []
        for _ in range(n):
            pt, p = point(p)
            pts.append(pt)
        return pts, p

    if base == 1:
        c, pos = point(pos)
        return {"type": "Point", "coordinates": c}, pos
    if base == 3:
        n = struct.unpack(e + "I", buf[pos:pos + 4])[0]
        pos += 4
        rings = []
        for _ in range(n):
            r, pos = ring(pos)
            rings.append(r)
        return {"type": "Polygon", "coordinates": rings}, pos
    if base in (4, 6):
        n = struct.unpack(e + "I", buf[pos:pos + 4])[0]
        pos += 4
        parts = []
        for _ in range(n):
            g, pos = _wkb(buf, pos)
            parts.append(g["coordinates"])
        return {"type": "MultiPoint" if base == 4 else "MultiPolygon", "coordinates": parts}, pos
    raise SourceError("the GeoPackage has lines or other shapes; only points and areas can be shown.")


def _from_gpkg(data: bytes, keep) -> tuple[list[dict], int | None]:
    with tempfile.NamedTemporaryFile(suffix=".gpkg") as tmp:
        tmp.write(data)
        tmp.flush()
        db = sqlite3.connect(tmp.name)
        tables = db.execute("SELECT table_name, column_name, srs_id FROM gpkg_geometry_columns").fetchall()
        if not tables:
            raise SourceError("the GeoPackage has no map layer.")
        table, geom_col, srs = tables[0]
        cur = db.execute(f'SELECT * FROM "{table}"')
        names = [d[0] for d in cur.description]
        feats = []
        for row in cur:
            props = {n: v for n, v in zip(names, row) if n != geom_col}
            if keep and not keep(props):
                continue
            blob = row[names.index(geom_col)]
            if not blob:
                continue
            flags = blob[3]
            envelope = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}.get((flags >> 1) & 7, 0)
            geom, _ = _wkb(blob, 8 + envelope)
            feats.append({"type": "Feature", "geometry": geom, "properties": props})
        db.close()
    return feats, srs


def _from_kml(data: bytes) -> tuple[list[dict], int]:
    root = ET.fromstring(data)
    ns = {"k": root.tag.split("}")[0].strip("{")} if root.tag.startswith("{") else {"k": ""}
    q = (lambda t: f"k:{t}") if ns["k"] else (lambda t: t)
    def coords(el):
        return [[float(v) for v in c.split(",")[:2]] for c in (el.text or "").split()]
    feats = []
    for pm in root.iter(f"{{{ns['k']}}}Placemark" if ns["k"] else "Placemark"):
        props = {"name": (pm.findtext(q("name"), namespaces=ns) or "").strip(),
                 "description": (pm.findtext(q("description"), namespaces=ns) or "").strip()}
        for sd in pm.iter(f"{{{ns['k']}}}Data" if ns["k"] else "Data"):
            props[sd.get("name")] = (sd.findtext(q("value"), namespaces=ns) or "").strip()
        polys = [[coords(pg.find(f".//{q('outerBoundaryIs')}//{q('coordinates')}", ns))]
                 for pg in pm.iter(f"{{{ns['k']}}}Polygon" if ns["k"] else "Polygon")]
        pts = [coords(pt.find(q("coordinates"), ns))[0] for pt in pm.iter(f"{{{ns['k']}}}Point" if ns["k"] else "Point")]
        if polys:
            geom = {"type": "Polygon", "coordinates": polys[0]} if len(polys) == 1 else {"type": "MultiPolygon", "coordinates": polys}
        elif pts:
            geom = {"type": "Point", "coordinates": pts[0]}
        else:
            continue
        feats.append({"type": "Feature", "geometry": geom, "properties": props})
    return feats, 4326


def _parse_7z(data: bytes, keep, crs_hint):
    """Unpack a .7z to a temporary folder (on disk: these files are big), zip it up lazily and read it."""
    try:
        import py7zr
    except ImportError:
        raise SourceError("the file is a .7z archive; the build needs the py7zr package (in requirements.txt).")
    with tempfile.TemporaryDirectory() as tmp:
        with py7zr.SevenZipFile(io.BytesIO(data)) as archive:
            archive.extractall(path=tmp)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as zf:
            for path in Path(tmp).rglob("*"):
                if path.is_file():
                    zf.write(path, path.relative_to(tmp).as_posix())
        return parse(buffer.getvalue(), "unpacked.zip", keep, crs_hint)


def _shapefile_in_zip(zf, files: list[str], shp: str, keep):
    base = shp[:-4]

    def sidecar(ext):
        name = next((n for n in files if n.lower() == (base + ext).lower()), None)
        return zf.read(name) if name else None
    dbf, prj, cpg = sidecar(".dbf"), sidecar(".prj"), sidecar(".cpg")
    encoding = (cpg or b"utf-8").decode("ascii", "ignore").strip() or "utf-8"
    if encoding.lower() in ("ansi 1252", "1252"):
        encoding = "cp1252"
    feats = [f for f in shapefile_reader.to_features(zf.read(shp), dbf, encoding) if not keep or keep(f["properties"])]
    prj_text = prj.decode("latin-1") if prj else ""
    return feats, projections.epsg_from_text(prj_text), prj_text


def parse(data: bytes, name: str, keep, crs_hint: int | None) -> tuple[list[dict], int | None, str]:
    """(features, EPSG of their coordinates, .prj text) from file contents."""
    name, _, inner = name.partition("#")
    lower = name.lower()
    if lower.endswith(".7z") or data[:6] == b"7z\xbc\xaf\x27\x1c":
        return _parse_7z(data, keep, crs_hint)
    if lower.endswith((".zip", ".kmz")) or data[:2] == b"PK":
        zf = zipfile.ZipFile(io.BytesIO(data))
        files = [n for n in zf.namelist() if not n.endswith("/") and "__MACOSX" not in n]
        if inner:
            files = [n for n in files if n.lower().endswith(inner.lower())] or files
        if not any(n.lower().endswith((".shp", ".geojson", ".json", ".gpkg", ".csv", ".kml")) for n in files):
            inner_7z = next((n for n in files if n.lower().endswith(".7z")), None)
            if inner_7z:                               # a 7-Zip archive inside the zip
                return _parse_7z(zf.read(inner_7z), keep, crs_hint)
        for ext in (".shp", ".geojson", ".json", ".gpkg", ".csv", ".kml"):
            hits = [n for n in files if n.lower().endswith(ext)]
            if not hits:
                continue
            # Every file of this type in the zip is read (e.g. one CSV per territory); Keep only picks the rows.
            feats, epsg, prj_text = [], crs_hint, ""
            for hit in hits:
                if ext == ".shp":
                    f, e, p = _shapefile_in_zip(zf, files, hit, keep)
                elif ext == ".csv":
                    with zf.open(hit) as raw:
                        f, e = _from_csv(io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace"), keep, crs_hint)
                    p = ""
                else:
                    f, e, p = parse(zf.read(hit), hit, keep, crs_hint)
                if f:
                    feats += f
                    epsg, prj_text = epsg or e, prj_text or p
            return feats, crs_hint or epsg, prj_text
        raise SourceError(f"the zip has no shapefile, GeoJSON, GeoPackage, CSV or KML (it has: {', '.join(files[:6])}).")
    if lower.endswith((".geojson", ".json")) or data.lstrip()[:1] == b"{":
        feats, epsg = _from_geojson(data)
        return [f for f in feats if not keep or keep(f.get("properties") or {})], crs_hint or epsg, ""
    if lower.endswith(".gpkg") or data[:16] == b"SQLite format 3\x00":
        feats, epsg = _from_gpkg(data, keep)
        return feats, crs_hint or epsg, ""
    if lower.endswith(".kml") or data.lstrip()[:5] == b"<?xml":
        feats, epsg = _from_kml(data)
        return [f for f in feats if not keep or keep(f["properties"])], 4326, ""
    if lower.endswith((".csv", ".txt")):
        feats, epsg = _from_csv(data, keep, crs_hint)
        return feats, epsg, ""
    if lower.endswith(".shp"):
        raise SourceError("a shapefile needs its .dbf and .prj files too: put them in one .zip and use that.")
    raise SourceError(f"can't read '{name}'. Use GeoJSON, a zipped shapefile, GeoPackage, CSV or KML.")


# ---------- one layer ----------
def load(row: dict, root: Path, drive) -> tuple[list[dict], list[str]]:
    """Features in longitude/latitude for one Layers row, and notes for the Check result column."""
    notes: list[str] = []
    keep = parse_keep_only(row.get("keep_only", ""))
    crs_hint = projections.epsg_from_text(row.get("crs", "")) if row.get("crs") else None
    features = []
    for source in [s for s in row["source"].split(" | ") if s.strip()]:
        data, name = fetch(source, root, drive, notes)
        feats, epsg, prj = parse(data, name, keep, crs_hint)
        sample = next((c for f in feats[:50] for c in _first_coord(f["geometry"])), None)
        projected = sample is not None and (abs(sample[0]) > 180 or abs(sample[1]) > 90)
        if projected or (epsg and epsg != 4326):
            if epsg is None and not prj:
                raise SourceError(f"{name}: coordinates aren't longitude/latitude and the system is unknown. "
                                  "Write its EPSG code in the Coordinate system column (e.g. 2154 or 5490).")
            try:
                convert = projections.to_lonlat(epsg, prj)
            except ValueError as e:
                raise SourceError(f"{name}: {e}. Write the EPSG code in the Coordinate system column.")
            feats = [{**f, "geometry": projections.reproject_geometry(f["geometry"], convert)} for f in feats]
            notes.append(f"converted from EPSG:{epsg}" if epsg else "converted from the .prj coordinate system")
        features += feats
    notes += apply_renames(features, row.get("rename", ""))
    return features, notes


def _first_coord(geom: dict):
    c = geom.get("coordinates")
    while isinstance(c, list) and c and isinstance(c[0], list):
        c = c[0]
    return [c] if isinstance(c, list) and len(c) >= 2 else []


# ---------- Google Drive ----------
def drive_reader(folder_id: str, service_account_json: str):
    """A function name -> bytes for files in the shared Drive folder (read-only)."""
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.service_account import Credentials

    creds = Credentials.from_service_account_info(json.loads(service_account_json),
                                                  scopes=["https://www.googleapis.com/auth/drive.readonly"])
    session = AuthorizedSession(creds)

    def read(name: str) -> bytes:
        q = f"'{folder_id}' in parents and name = '{name.replace(chr(39), chr(92) + chr(39))}' and trashed = false"
        r = session.get("https://www.googleapis.com/drive/v3/files",
                        params={"q": q, "fields": "files(id,name,mimeType)", "supportsAllDrives": "true",
                                "includeItemsFromAllDrives": "true"})
        if r.status_code == 404 or r.status_code == 403:
            raise SourceError("the robot can't open the Drive folder. Share it with the service account and "
                              "enable the Google Drive API (see the README).")
        files = r.json().get("files", [])
        if not files:
            raise SourceError(f"no file called '{name}' in the Drive folder.")
        f = files[0]
        if f["mimeType"].startswith("application/vnd.google-apps"):
            raise SourceError(f"'{name}' is a Google Docs/Sheets file. Upload the original file instead.")
        content = session.get(f"https://www.googleapis.com/drive/v3/files/{f['id']}",
                              params={"alt": "media", "supportsAllDrives": "true"})
        if content.status_code != 200:
            raise SourceError(f"couldn't download '{name}' from Drive ({content.status_code}).")
        return content.content
    return read
