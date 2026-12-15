#!/usr/bin/env python3
"""
publish.py - the whole pipeline in one command: sheet -> graph -> public map.

  1. Read Página1 and check every row; any problem stops the run and names the row to fix
  2. Look up new place names and add them to the Places tab
  3. Read the Relationships tab (pathway legs); problems there are warnings, not stops
  4. Check the area layers in layers/ and work out which places fall in which zones
  5. Update the Neo4j graph (if it can't be reached, the map is built from the sheet instead)
  6. Write the public map files, the layers and the map page into site/

On GitHub this runs from .github/workflows/publish-map.yml, which then puts site/ online.

Run it on your own computer, without Google or Neo4j:
  python scripts/publish.py --csv Pagina1.csv --places places.csv --no-graph
  python -m http.server -d site 8000        then open http://localhost:8000
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import area_layers  # noqa: E402
import map_files  # noqa: E402
import pagina1  # noqa: E402
import places  # noqa: E402
import relationships  # noqa: E402
from validate_sheet import load_guide, validate  # noqa: E402

# Backup basemap (Natural Earth 1:50m via world-atlas), drawn only if the OpenFreeMap tiles can't load.
BACKUP_BASEMAP = {
    "land.geojson": ("https://cdn.jsdelivr.net/npm/world-atlas@2/land-50m.json", "land"),
    "countries.geojson": ("https://cdn.jsdelivr.net/npm/world-atlas@2/countries-50m.json", "countries"),
}


# ---------- run summary (printed, and shown on the GitHub run page) ----------
class Report:
    def __init__(self):
        self.lines: list[str] = []

    def say(self, line: str = "") -> None:
        print(line)
        self.lines.append(line)

    def section(self, title: str, items: list[str], footer: str = "") -> None:
        if not items:
            return
        self.say("")
        self.say(f"### {title}")
        for item in items:
            self.say(f"- {item}")
        if footer:
            self.say(footer)

    def finish(self, ok: bool) -> None:
        path = os.getenv("GITHUB_STEP_SUMMARY")
        if not path:
            return
        head = "## Map published" if ok else "## Map not published: fix the sheet and run again"
        body = "\n".join(f"- {l}" if l and not l.startswith(("#", "-")) else l for l in self.lines)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{head}\n\n{body}\n")

    def stop(self, problems: list[str]) -> None:
        self.section(f"{len(problems)} thing(s) to fix in the sheet", problems)
        self.say("")
        self.say("The public map was not changed. Fix these in Página1, then run the workflow again.")
        self.finish(ok=False)
        sys.exit(1)


# ---------- inputs ----------
def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Publish the map from the sheet")
    p.add_argument("--csv", type=Path, help="read Página1 from a CSV file instead of Google")
    p.add_argument("--places", type=Path, default=ROOT / "places.csv", help="Places file used with --csv")
    p.add_argument("--relationships", type=Path, help="Relationships tab as a CSV file, used with --csv")
    p.add_argument("--no-graph", action="store_true", help="skip Neo4j and build the map from the sheet")
    p.add_argument("--out", type=Path, default=ROOT / "site")
    p.add_argument("--lookup-file", type=Path, help=argparse.SUPPRESS)   # canned place lookups, for tests
    return p.parse_args()


def open_source(args, config):
    """The live Google Sheet, or local CSV files when --csv is given."""
    from sheet_io import GoogleSheet, LocalFiles

    if args.csv:
        tabs = {config["relationships_tab"]: args.relationships} if args.relationships else {}
        return LocalFiles(args.csv, args.places, tabs)
    key = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    if not key:
        sys.exit("No GOOGLE_SERVICE_ACCOUNT_JSON secret. See the README, step 'Let GitHub read the sheet'.")
    return GoogleSheet(config["sheet_id"], key, config["data_tab"], config["places_tab"])


def place_lookup(args):
    if args.lookup_file:
        canned = json.loads(args.lookup_file.read_text(encoding="utf-8"))
        return canned.get
    repo = os.getenv("GITHUB_REPOSITORY", "local")
    return places.Nominatim(f"MTE-kepone-map/1.0 (+https://github.com/{repo})")


# ---------- steps ----------
def read_records(source, config, book, lookup, report) -> tuple[list[dict], list[str]]:
    """Steps 1-2: Página1 rows -> records with their places. Stops the run on any problem."""
    guide = load_guide(HERE / "mte_column_guide.csv")
    header, raw = source.read_data()
    if not pagina1.is_pagina1(header):
        sys.exit(f"The '{config['data_tab']}' tab doesn't look like Página1 (columns: {', '.join(header)}).")
    rows, notes, problems = pagina1.convert(raw, header, guide)
    report.say(f"Read {len(rows)} records from {config['data_tab']}.")

    errors, _ = validate(rows, pagina1.OUT_COLUMNS, guide)
    # A PDF whose rights aren't cleared is fine: the record is published with its link, the PDF waits.
    problems += [e for e in errors if "a PDF can only be hosted" not in e]

    names = [r[c] for r in rows for c in ("node_1", "node_2", "node_3") if r.get(c)]
    place_notes, place_problems = places.resolve(names, book, lookup)
    source.add_places(book.added)          # saved even if the run stops, so lookups aren't repeated
    problems += place_problems
    if problems:
        report.stop(problems)
    report.section("New places (check that each landed in the right spot)", place_notes,
                   "If one is wrong, write that place more fully in Página1 (e.g. 'Paris, France') and run again.")

    records = [map_files.build_record(r, book.info) for r in rows if r.get("id")]
    return records, notes


def read_pathways(source, config, records, book, lookup, report) -> tuple[list[dict], list[str]]:
    """Step 3: Relationships tab -> pathway legs with both ends placed. Problems are warnings."""
    tab = config["relationships_tab"]
    raw = source.read_tab(tab)
    if raw is None:
        report.say(f"No '{tab}' tab yet: the map has no pathways. See the README to add one.")
        return [], []

    legs, warnings = relationships.convert(raw, {r["id"] for r in records})
    already = len(book.added)
    notes, problems = places.resolve([n for leg in legs for n in (leg["from"], leg["to"])], book, lookup)
    source.add_places(book.added[already:])
    report.section("New places from the Relationships tab (check that each landed in the right spot)", notes)

    placed = []
    for leg in legs:
        a, b = book.info(leg["from"]), book.info(leg["to"])
        unplaced = next((name for name, info in ((leg["from"], a), (leg["to"], b))
                         if not info or info["lat"] is None), None)
        if unplaced:
            warnings.append(f"Relationship {leg['id']} skipped: '{unplaced}' has no map position (see the Places tab).")
            continue
        placed.append({**leg, "from_site": a, "to_site": b})
    warnings += problems
    report.say(f"Read {len(placed)} relationships from {tab}"
               + (f" ({len(warnings)} warning(s), below)." if warnings else "."))
    return placed, warnings


def check_layers(records, legs, report):
    """Step 4: area layers and the spatial join, for every place on the map."""
    places_now = {s["name"]: s for rec in records for s in rec["sites"]}
    for leg in legs:
        for end in (leg["from_site"], leg["to_site"]):
            places_now.setdefault(end["name"], end)
    layer_files, layer_meta, areas, warnings = area_layers.build(ROOT / "layers", places_now)
    c = layer_meta["counts"]
    report.say(f"Area layers: {c['real']} real, {c['synthetic']} synthetic placeholder(s), {c['missing']} still needed"
               + (f", {c['error']} left off the map (see below)" if c["error"] else "")
               + f"; {len(areas)} place(s) fall in or near a layer.")
    return layer_files, layer_meta, areas, warnings


def sync_graph(args, records, legs, layer_meta, areas, pdfs, report) -> tuple[list[dict], dict]:
    """Step 5: update Neo4j and read the map's records back from it. Falls back to the sheet."""
    creds = [os.getenv(k) for k in ("NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD")]
    report.say("")
    if args.no_graph:
        report.say("Graph: skipped (--no-graph).")
    elif not all(creds):
        report.say("WARNING: Graph not updated: the NEO4J_URI / NEO4J_USERNAME / NEO4J_PASSWORD secrets aren't set. "
                   "The map was built straight from the sheet.")
    else:
        import graph
        try:
            rows, sites, counts = graph.sync_and_read(*creds, records, legs, layer_meta, areas)
            report.say("Graph updated: " + ", ".join(f"{n} {label}" for label, n in counts.items()) + ".")
            return map_files.docs_from_graph(rows, pdfs), sites
        except Exception as e:
            report.say(f"WARNING: Graph not updated ({type(e).__name__}: {e}). If the Neo4j database is paused, "
                       "open console.neo4j.io and click Resume, then run again. The map was built straight from the sheet.")
    return map_files.docs_from_records(records, pdfs)


def write_site(out: Path, outputs: dict, layer_files: dict, docs: list[dict]) -> list[str]:
    """Step 6: everything the static site needs. Returns the PDFs that were hosted."""
    if out.exists():
        shutil.rmtree(out)
    data = out / "data"
    (data / "layers").mkdir(parents=True)
    for name, content in outputs.items():
        (data / name).write_text(json.dumps(content, ensure_ascii=False, indent=1), encoding="utf-8")
    for name, content in layer_files.items():
        (data / "layers" / name).write_text(json.dumps(content, ensure_ascii=False, separators=(",", ":")),
                                            encoding="utf-8")
    shutil.copy(ROOT / "frontend" / "index.html", out / "index.html")
    hosted = [d["pdf"] for d in docs if d["pdf"]]
    if hosted:
        (out / "files").mkdir()
        for path in hosted:
            shutil.copy(ROOT / path, out / path)
    (out / ".nojekyll").write_text("")
    save_backup_basemap(data)
    return hosted


def save_backup_basemap(folder: Path) -> None:
    """A missing file is not an error: the backup basemap is just plainer."""
    import urllib.request
    from topojson_to_geojson import convert

    for name, (url, obj) in BACKUP_BASEMAP.items():
        local = ROOT / "frontend" / url.rsplit("/", 1)[1]      # a copy in frontend/ is used if present
        try:
            if local.exists():
                raw = local.read_bytes()
            else:
                with urllib.request.urlopen(url, timeout=30) as r:
                    raw = r.read()
            geojson = convert(json.loads(raw), obj)
            (folder / name).write_text(json.dumps(geojson, separators=(",", ":")), encoding="utf-8")
        except Exception as e:
            print(f"NOTE  Couldn't prepare {name} ({e}); the backup basemap will be plainer.")


def map_url() -> str:
    repo = os.getenv("GITHUB_REPOSITORY", "")
    if "/" not in repo:
        return ""
    owner, name = repo.split("/", 1)
    if name.lower() == f"{owner.lower()}.github.io":
        return f"https://{owner.lower()}.github.io/"
    return f"https://{owner.lower()}.github.io/{name}/"


# ---------- main ----------
def main() -> None:
    args = parse_args()
    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    config.setdefault("relationships_tab", "Relationships")
    report = Report()
    source = open_source(args, config)
    book = places.PlaceBook(source.read_places())
    lookup = place_lookup(args)

    records, notes = read_records(source, config, book, lookup, report)
    legs, leg_warnings = read_pathways(source, config, records, book, lookup, report)
    layer_files, layer_meta, areas, layer_warnings = check_layers(records, legs, report)

    pdfs = {f.name for f in (ROOT / "files").glob("*.pdf")}
    docs, sites = sync_graph(args, records, legs, layer_meta, areas, pdfs, report)

    outputs = map_files.build_outputs(docs, sites, legs, areas, layer_meta)
    map_files.safety_check(outputs)
    hosted = write_site(args.out, outputs, layer_files, docs)

    report.section("Area layers: check these (see layers/README.md)", layer_warnings)
    report.section("Relationships tab: check these rows", leg_warnings)
    m = outputs["meta.json"]
    report.say(f"Map: {m['documents']} records, {m['sites']} places, {m['connections']} connections, "
               f"{m['year_min']}–{m['year_max']}, {m['pathways']} pathway leg(s) in {len(m['routes'])} route(s). "
               f"{len(hosted)} PDF(s) hosted.")
    waiting = [d["id"] for d in docs if d["pdf_pending"]]
    if waiting:
        report.say(f"PDFs not hosted yet (rights not cleared, or file not in files/): {', '.join(waiting)}.")
    for n in notes:
        print(f"NOTE  {n}")
    if url := map_url():
        report.say("")
        report.say(f"**Open the map: {url}** (refresh the page if it still shows the old version)")
    report.finish(ok=True)


if __name__ == "__main__":
    main()
