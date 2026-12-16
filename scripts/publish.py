#!/usr/bin/env python3
"""
publish.py - the whole pipeline in one command: sheet -> graph -> public map.

  1. Read Página1 and check every row; any problem stops the run and names the row to fix
  2. Look up new place names and add them to the Places tab
  3. Read the Relationships tab (pathway legs); problems there are warnings, not stops
  4. Read the area layers listed in the Layers tab (download, convert, check) and work out which
     places fall in which zones
  5. Update the Neo4j graph (if it can't be reached, the map is built from the sheet instead)
  6. Write the public map files, the layers and the map page into site/
  7. Write a "Check result" next to every row of Página1, Relationships and Layers, so the team
     sees what to fix without opening GitHub (this happens even when the run stops)

On GitHub this runs from .github/workflows/publish-map.yml, which then puts site/ online.

Run it on your own computer, without Google or Neo4j:
  python scripts/publish.py --csv Pagina1.csv --places places.csv --no-graph
  python -m http.server -d site 8000        then open http://localhost:8000
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import area_layers  # noqa: E402
import layer_sources  # noqa: E402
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

    def finish(self, ok: bool, published: bool = True) -> None:
        path = os.getenv("GITHUB_STEP_SUMMARY")
        if not path:
            return
        head = ("## Map published" if published else "## Map kept as it was: Neo4j couldn't be reached") if ok \
            else "## Map not published: fix the sheet and run again"
        body = "\n".join(f"- {l}" if l and not l.startswith(("#", "-")) else l for l in self.lines)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{head}\n\n{body}\n")

    def stop(self, problems: list[str]) -> None:
        self.section(f"{len(problems)} thing(s) to fix in the sheet", problems)
        self.say("")
        self.say("The public map was not changed. Fix these in Página1, then run the workflow again.")
        self.finish(ok=False)
        sys.exit(1)


# ---------- check results written back to the sheet ----------
CHECK_COLUMN = "Check result (automatic)"


class Feedback:
    """Messages per tab and sheet row; written to each tab's Check result column at the end of the run."""
    def __init__(self):
        self.rows: dict[str, dict[int, list[str]]] = defaultdict(lambda: defaultdict(list))
        self.ready: dict[str, dict[int, str]] = {}           # tabs whose texts are already final (Layers)

    def add(self, tab: str, row: int, message: str) -> None:
        self.rows[tab][row].append(message)

    def write(self, source, tabs: list[str]) -> None:
        today = date.today().isoformat()
        for tab in tabs:
            if tab in self.ready:
                texts = self.ready[tab]
            else:
                texts = {}
                for row, msgs in self.rows.get(tab, {}).items():
                    fixes = [m for m in msgs if not m.startswith("Note:")]
                    notes = [m[5:].strip().rstrip(".") for m in msgs if m.startswith("Note:")]
                    head = "FIX: " + " | ".join(fixes) if fixes else "OK"
                    texts[row] = head + (f" (note: {'; '.join(notes)})" if notes else "") + f" · {today}"
            try:
                source.write_results(tab, CHECK_COLUMN, texts, default=f"OK · {today}")
            except Exception as e:                       # never let feedback break a run
                print(f"NOTE  Couldn't write check results to the {tab} tab ({e}).")


def rows_for_message(message: str, id_rows: dict[str, int], node_rows: list[tuple[int, str]]) -> list[int]:
    """Which sheet rows a Página1 message is about: by record ID, by 'row N', or by a place name."""
    m = re.match(r"\s*(MTE-[A-Za-z]{2}-\d{3})\b", message)
    if m and m.group(1).upper() in id_rows:
        return [id_rows[m.group(1).upper()]]
    m = re.match(r"\s*row (\d+)\b", message, re.I)
    if m:
        return [int(m.group(1))]
    m = re.search(r"[Pp]lace '([^']+)'", message)
    if m:
        name = m.group(1).casefold()
        return [r for r, nodes in node_rows if name in [n.strip().casefold() for n in nodes.split(";")]]
    return []


def _after_tag(message: str) -> str:
    """'MTE-BR-001: could not read the date' -> 'could not read the date'."""
    return re.sub(r"^\s*(MTE-[A-Za-z]{2}-\d{3}|row \d+)\s*[:,]\s*", "", message, flags=re.I)


# ---------- inputs ----------
def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Publish the map from the sheet")
    p.add_argument("--csv", type=Path, help="read Página1 from a CSV file instead of Google")
    p.add_argument("--places", type=Path, default=ROOT / "places.csv", help="Places file used with --csv")
    p.add_argument("--relationships", type=Path, help="Relationships tab as a CSV file, used with --csv")
    p.add_argument("--layers", type=Path, help="Layers tab as a CSV file, used with --csv")
    p.add_argument("--no-graph", action="store_true", help="skip Neo4j and build the map from the sheet")
    p.add_argument("--out", type=Path, default=ROOT / "site")
    p.add_argument("--lookup-file", type=Path, help=argparse.SUPPRESS)   # canned place lookups, for tests
    return p.parse_args()


def open_source(args, config):
    """The live Google Sheet, or local CSV files when --csv is given."""
    from sheet_io import GoogleSheet, LocalFiles

    if args.csv:
        tabs = {config["relationships_tab"]: args.relationships, config["layers_tab"]: args.layers}
        tabs = {k: v for k, v in tabs.items() if v}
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
def read_records(source, config, book, lookup, report, feedback) -> tuple[list[dict], list[str]]:
    """Steps 1-2: Página1 rows -> records with their places. Stops the run on any problem."""
    guide = load_guide(HERE / "mte_column_guide.csv")
    header, raw = source.read_data()
    tab = config["data_tab"]
    id_col = next((h for h in header if h.strip().casefold() == "id"), "ID")
    node_col = next((h for h in header if h.strip().casefold() == "node"), "Node")
    id_rows = {(r.get(id_col) or "").strip().upper(): i for i, r in enumerate(raw, start=2) if (r.get(id_col) or "").strip()}
    node_rows = [(i, r.get(node_col) or "") for i, r in enumerate(raw, start=2)]

    def tell(messages: list[str], note: bool = False) -> None:
        for msg in messages:
            for row in rows_for_message(msg, id_rows, node_rows):
                feedback.add(tab, row, ("Note: " if note else "") + _after_tag(msg))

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
    tell(problems)
    tell([n for n in notes if rows_for_message(n, id_rows, node_rows)], note=True)
    if problems:
        report.stop(problems)
    report.section("New places (check that each landed in the right spot)", place_notes,
                   "If one is wrong, write that place more fully in Página1 (e.g. 'Paris, France') and run again.")

    records = [map_files.build_record(r, book.info) for r in rows if r.get("id")]
    return records, notes


def read_pathways(source, config, records, book, lookup, report, feedback) -> tuple[list[dict], list[str]]:
    """Step 3: Relationships tab -> pathway legs with both ends placed. Problems are warnings."""
    tab = config["relationships_tab"]
    raw = source.read_tab(tab)
    if raw is None:
        report.say(f"No '{tab}' tab yet: the map has no pathways. See the README to add one.")
        return [], []
    id_rows = {(r.get("ID") or "").strip(): i for i, r in enumerate(raw, start=2) if (r.get("ID") or "").strip()}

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
    for w in warnings:
        m = re.match(r"Relationships row (\d+)", w) or re.match(r"Relationship (\S+) skipped", w)
        row = (int(m.group(1)) if m.group(1).isdigit() else id_rows.get(m.group(1))) if m else None
        if row:
            text = re.sub(r"^Relationships? (row \d+( \([^)]*\))?|\S+)\s*", "", w).lstrip(": ")
            feedback.add(tab, row, re.sub(r"^skipped:\s*", "not on the map: ", text))
    report.say(f"Read {len(placed)} relationships from {tab}"
               + (f" ({len(warnings)} warning(s), below)." if warnings else "."))
    return placed, warnings


def drive_for(config):
    """Reads files from the shared Drive folder, if one is set up (config.json: drive_folder_id)."""
    folder, key = config.get("drive_folder_id"), os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    if not folder or not key:
        return None
    try:
        return layer_sources.drive_reader(folder, key)
    except Exception as e:
        print(f"NOTE  Couldn't connect to the Drive folder ({e}).")
        return None


def check_layers(source, config, records, legs, report, feedback):
    """Step 4: area layers and the spatial join, for every place on the map."""
    places_now = {s["name"]: s for rec in records for s in rec["sites"]}
    for leg in legs:
        for end in (leg["from_site"], leg["to_site"]):
            places_now.setdefault(end["name"], end)
    sheet_rows = source.read_tab(config["layers_tab"])
    layer_files, layer_meta, areas, warnings, results = area_layers.build(ROOT, places_now, sheet_rows, drive_for(config))
    feedback.ready[config["layers_tab"]] = results
    c = layer_meta["counts"]
    report.say(f"Area layers: {c['real']} real, {c['inferred']} inferred, {c['synthetic']} synthetic placeholder(s), {c['missing']} still needed"
               + (f", {c['error']} left off the map (see below)" if c["error"] else "")
               + f"; {len(areas)} place(s) fall in or near a layer.")
    return layer_files, layer_meta, areas, warnings


class GraphUnavailable(Exception):
    """Neo4j couldn't be reached: the public map is left as it is."""


def sync_graph(args, records, legs, layer_meta, areas, pdfs, report):
    """Step 5: update Neo4j, then read back everything the map draws, so the map is built from the graph.
    Returns (docs, sites, legs, areas, insights). Raises GraphUnavailable if Neo4j can't be reached.
    insights (chains and hubs) come only from the graph; without it the map hides that feature."""
    creds = [os.getenv(k) for k in ("NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD")]
    report.say("")
    if args.no_graph:
        report.say("Graph: skipped (--no-graph). The map was built straight from the sheet.")
    elif not all(creds):
        report.say("WARNING: Graph not updated: the NEO4J_URI / NEO4J_USERNAME / NEO4J_PASSWORD secrets aren't set. "
                   "The map was built straight from the sheet.")
    else:
        import graph
        try:
            g = graph.sync_and_read(*creds, records, legs, layer_meta, areas)
        except Exception as e:
            raise GraphUnavailable(f"{type(e).__name__}: {e}") from e
        report.say("Graph updated: " + ", ".join(f"{n} {label}" for label, n in g["counts"].items())
                   + ". The map was built from the graph.")
        ins = g["insights"]
        if not ins.get("available"):
            report.say(f"WARNING: Graph analysis (chains and relay points) failed: {ins.get('error')}. "
                       "The map was still published, without that feature.")
        else:
            report.say(f"Graph analysis: {sum(len(v) for v in ins['chains'].values())} chain(s) from "
                       f"{len(ins['chains'])} place(s); relay points: "
                       + (", ".join(h["site"] for h in ins["hubs"] if h["relay"]) or "none") + ".")
        return map_files.docs_from_graph(g["docs"], pdfs), g["sites"], g["legs"], g["areas"], ins
    docs, sites = map_files.docs_from_records(records, pdfs)
    return docs, sites, legs, areas, {"available": False}


def keep_last_map(reason: str, report) -> None:
    """Neo4j is down: tell the workflow not to deploy, so the last good map stays online."""
    report.say(f"WARNING: Neo4j couldn't be reached ({reason}). The map was NOT updated: the last version stays "
               "online. If the database is paused, open console.neo4j.io and click Resume, then run again. "
               "Check results in the sheet were still updated.")
    if out := os.getenv("GITHUB_OUTPUT"):
        with open(out, "a", encoding="utf-8") as f:
            f.write("publish=false\n")
    report.finish(ok=True, published=False)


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
    config.setdefault("layers_tab", "Layers")
    report, feedback = Report(), Feedback()
    source = open_source(args, config)
    try:
        run(args, config, source, report, feedback)
    finally:                                   # even when the run stops on a problem in the sheet
        feedback.write(source, [config["data_tab"], config["relationships_tab"], config["layers_tab"]])


def run(args, config, source, report, feedback) -> None:
    book = places.PlaceBook(source.read_places())
    lookup = place_lookup(args)

    records, notes = read_records(source, config, book, lookup, report, feedback)
    legs, leg_warnings = read_pathways(source, config, records, book, lookup, report, feedback)
    layer_files, layer_meta, areas, layer_warnings = check_layers(source, config, records, legs, report, feedback)

    pdfs = {f.name for f in (ROOT / "files").glob("*.pdf")}
    try:
        docs, sites, legs, areas, insights = sync_graph(args, records, legs, layer_meta, areas, pdfs, report)
    except GraphUnavailable as e:
        return keep_last_map(str(e), report)

    outputs = map_files.build_outputs(docs, sites, legs, areas, layer_meta)
    outputs["graph.json"] = insights if insights.get("available") else {"available": False}   # errors stay in the log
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
    if out := os.getenv("GITHUB_OUTPUT"):
        with open(out, "a", encoding="utf-8") as f:
            f.write("publish=true\n")
    report.finish(ok=True)


if __name__ == "__main__":
    main()
