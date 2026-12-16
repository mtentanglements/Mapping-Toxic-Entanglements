# Architecture and decisions

How the Mapping Toxic Entanglements platform fits together, why it was built this way, and what comes next. Written for whoever develops it after the current builder.

## 1. The system today

```
Google Sheet                          GitHub Actions (nightly + on demand)             Outputs
─────────────                         ─────────────────────────────────────            ───────
Página1        records (documents) ─┐  scripts/publish.py                          ┌─ Neo4j AuraDB (graph)
Relationships  pathway legs        ─┼─▶  1 read + check rows                       │
Places         place cache  ◀──────┘     2 geocode new places (Nominatim) ─────────┤
                                         3 check area layers + spatial join         │
layers/ (repo) GeoJSON from QGIS ──────▶   (area_layers.py, plain Python)            │
                                         4 sync the graph ──────────────────────────┘
                                         5 write public map files ──▶ GitHub Pages (static site)
                                                                       └ MapLibre GL JS page,
                                                                         OpenFreeMap basemap
```

- **The sheet is the source of truth.** Researchers edit only the sheet. Every run rebuilds the graph and the map from it, so nothing has to be fixed in two places.
- **The website is static.** Visitors never touch a database; the map loads JSON/GeoJSON files written by the build. It is free to host, fast, and keeps working if Neo4j is paused.
- **Neo4j is the knowledge base**, not the website's back end. It is where the network can be queried and explored (Neo4j Browser / Bloom).

### Files the build publishes (`site/data/`)

| File | Contents |
|---|---|
| `documents.json` | Public fields of each record (whitelist in `map_files.PUBLIC_FIELDS`) |
| `sites.geojson` | One point per place, with record counts and years |
| `connections.geojson` | Undirected lines between places named in the same record (co-occurrence) |
| `pathways.geojson` | Directed, typed, dated legs from the Relationships tab |
| `meta.json` | Build time, counts, year range, route names, number of synthetic layers |
| `layers.json` | The layer catalog for the map (from the sheet's Layers tab): status (real / synthetic / missing), colours, extent, where the real data comes from |
| `layers/<id>.geojson` | Each area layer that passed its checks (every feature carries `synthetic: true/false`) |
| `land.geojson`, `countries.geojson` | Backup basemap (Natural Earth 1:50m via world-atlas), only drawn if OpenFreeMap can't be reached |

`sites.geojson` also lists, for each place, the area layers it falls inside or near (`areas`), from the spatial join.

`map_files.safety_check` stops the build if a private field (`notes`, `found_by`, `entered_by`, …) would be published.

### Graph model (Neo4j)

```
(:Document {id, title, date, register, passages, ...})
   -[:COVERS {role}]-> (:Site {name, lat, lon, site_type})
   -[:CREATED_BY]->    (:Organization {name})
(:Regulation {id}) -[:DOCUMENTED_IN]-> (:Document)
                   -[:ISSUED_BY]-> (:Organization)
                   -[:REGULATES]-> (:Site)

Typed pathway edges (from the Relationships tab):
(:Site)-[:COMMODITY_CHAIN   {id, route, start, end, evidence, record_ids, actors, description}]->(:Site)
(:Site)-[:REGULATORY_LINK   {...}]->(:Site)
(:Site)-[:OWNERSHIP_CHAIN   {...}]->(:Site)
(:Site)-[:MIGRATION_PATHWAY {...}]->(:Site)
(:Organization)-[:OWNS {id, start, end, evidence, record_ids}]->(:Organization)   ownership rows naming two actors
(:Organization)-[:BASED_IN]->(:Site)

Area layers and the spatial join (from layers/):
(:AreaLayer {id, title, status, kind, synthetic, real_source, features})
(:Site)-[:WITHIN {features, summary}]->(:AreaLayer)
(:Site)-[:NEAR   {features, km, summary}]->(:AreaLayer)
```

Example queries:

```cypher
// Every documented commodity movement into Cameroon, oldest first
MATCH (a:Site)-[r:COMMODITY_CHAIN]->(b:Site {name: "Cameroon"})
RETURN a.name, r.start, r.evidence, r.record_ids ORDER BY r.start;

// The evidence behind one leg
MATCH ()-[r {id: "REL-009"}]->() UNWIND r.record_ids AS rid
MATCH (d:Document {id: rid}) RETURN d.id, d.title, d.register;

// Chains of two or more commodity legs (e.g. Brazil → France → Martinique)
MATCH p = (:Site)-[:COMMODITY_CHAIN*2..]->(:Site) RETURN p;

// Places that received kepone/chlordecone and sit in or near a REAL contamination layer
// (drop the status filter to include synthetic placeholders while testing)
MATCH (a:Site)-[r:COMMODITY_CHAIN]->(b:Site)-[w:WITHIN|NEAR]->(z:AreaLayer {status: "real"})
RETURN b.name, z.title, w.summary, r.start, r.evidence;
```

### Front end (`frontend/index.html`)

One file, plain JavaScript, with **MapLibre GL JS 5** (loaded from the jsDelivr CDN, version pinned) as the map engine. Basemap: OpenFreeMap's Positron style (free, no key); if it can't load, a plain backup drawn from Natural Earth outlines. Places are HTML buttons (keyboard and screen-reader friendly), lines and areas are MapLibre layers, the timeline is SVG.

- **Globe and flat map:** MapLibre's globe and Mercator projections, switched with one button.
- **Area layers:** a Layers panel lists every layer in `layers.json` with its status. Synthetic layers carry SYNTHETIC tags on the map, a note at the top and dashed outlines; missing layers are listed as "Needed" with their source. Clicking a feature shows its values; clicking a place lists the layers it falls in or near.

- **Evidence views (multi-register toggle):** All evidence, Contamination data, Commodity chains, Regulatory records, Epidemiological studies, Oral testimonies. Each view is a rule over a record's Register and Passage (`VIEWS` in the script); a record can be in several views. Each view also says which pathway types it shows (Commodity chains → commodity + ownership; Regulatory records → regulatory; Oral testimonies → migration).
- **Pathways:** arrows colored by type and dashed by evidence level. A reader picks a route and steps through its legs in date order; each step shows the leg's description and evidence, and the record list switches to the supporting records.
- **Timeline:** filters records, places, connections and pathways by year.

## 2. Decision records

**ADR-1: Google Sheet as the editing interface.** The team is non-technical and already works in the sheet. Validation happens in the build and failures name the row. *Revisit when* Omeka S is running: it may become the place records are edited (see Roadmap).

**ADR-2: Static site rebuilt nightly, not a live database website.** Free hosting, nothing to keep running for visitors, and the site survives a paused database. *Cost:* changes appear after a run (minutes), not instantly.

**ADR-3: Neo4j for the network.** The project's subject is a network of places, actors, documents and regulations; graph queries (chains, paths, neighbours) are natural there. The free AuraDB tier pauses when idle; the nightly run keeps it awake.

**ADR-13: The map is built from the graph (v7.2, December 2026).** The PI's brief makes the graph the platform's core, with the map built on it. Each run writes the sheet into Neo4j, then reads back everything the map draws (records, places, pathway legs, area links) and builds the map files from that. If Neo4j can't be reached, the run still writes Check results to the sheet but does not deploy, so the last good map stays online. Without Neo4j secrets (first setup, or local runs with `--no-graph`) the map is built straight from the sheet. Editing happens only in the sheet: anything changed directly in Neo4j is overwritten by the next run.

**ADR-14: The graph does analysis, not only storage (v7.3, December 2026).** Neo4j earns its place by answering questions a spreadsheet can't: variable-length, time-ordered chains of movement between places, and which places relay kepone onward. These are computed with plain Cypher at publish time (no APOC or Graph Data Science, which AuraDB Free lacks) and published as `data/graph.json`, so the public map stays static and serverless. Regulatory links are kept out of chains because they record authority, not movement. Chains are only as good as place names: "France" and "Paris, France" are different nodes, so keep names consistent in the sheet. *Revisit when* researchers need to ask their own questions live; then add a small read-only query service in front of Neo4j.

**ADR-4: Two kinds of lines.** *Connections* (places named in the same record) are derived automatically and say nothing about direction. *Pathways* (Relationships tab) are researcher judgments: direction, type, movement date, evidence level. Keeping them separate stops co-occurrence from being read as movement.

**ADR-5: Evidence levels are part of the data.** Every pathway is `documented`, `testimony` or `inferred`, shown visually. Uneven documentation (for example, little public data on Cameroon) is shown rather than hidden.

**ADR-6: Movement dates, not document dates, order a route.** A 2019 hearing can describe 1966 shipments; routes are ordered by when the movement happened.

**ADR-7 (superseded by ADR-10): Custom canvas renderer.** Used up to v5. Light and good for points and arcs, but it couldn't draw polygons, georeferenced rasters, detailed basemaps or demographic shading.

**ADR-10: MapLibre GL JS with an OpenFreeMap basemap (v6, December 2026).** The PI's brief names Leaflet or MapLibre. MapLibre was chosen because it does globe and flat views, vector and raster layers, and data-driven styling in one open-source library. OpenFreeMap needs no account or key and has no usage limits, but it is a donation-run service. The page falls back to a plain Natural Earth basemap if it is down. To self-host later, a Protomaps PMTiles file on GitHub Pages works with the same page.

**ADR-11: Layers listed in the sheet, fetched and converted by the build.** Researchers add a row to the Layers tab with a link or a Drive file; the nightly build downloads it, reads GeoJSON / shapefile / GeoPackage / CSV / KML in plain Python, converts coordinates (pyproj, with built-in UTM, Lambert-93 and Web Mercator as a fallback), applies Keep only and Rename columns, checks it and writes the result back to the row. This keeps conversion out of people's hands and out of QGIS except for tracing scanned maps. *Revisit when* a layer passes about 20 MB on the map, needs polygon overlays (area of overlap, buffers), or rasters arrive: then add geopandas/shapely and PMTiles, still without a database.

**ADR-12: Synthetic placeholders, always labelled.** Missing spatial data is replaced by invented layers with the same files and columns as the real ones, so the platform, graph and map can be built and tested now and researchers can see exactly what to deliver. The catalog, not the file, decides the status. A synthetic layer is labelled on the map, in place panels, in the graph (`AreaLayer.status`) and in the run summary. `make_synthetic_layers.py` never overwrites a layer marked real.

**ADR-8: Privacy by whitelist.** Only listed fields are published; the build fails rather than publish a private field. Places below town level are rounded to about 5 km. This will need extending for demographic and exposure data (see Governance).

**ADR-9: Claude-added data is marked.** Rows added by Claude carry "Claude (verify or remove)" in *Found by* and a reason in *Notes*. They are publishable but meant to be verified by a researcher.

## 3. Roadmap

The order matters: each step unlocks the next.

1. ~~Move the map to MapLibre GL.~~ **Done in v6.**
2. **Area layers from QGIS.** The pipeline is built in v6 (`layers/`, catalog, checks, spatial join, graph, map), running on synthetic placeholders. **Next:** replace the placeholders with real data, starting with Guadeloupe's chlordecone zones (downloadable now) and geoBoundaries admin boundaries. See `layers/README.md`.
3. **Omeka S integration.** Use the record ID (`MTE-…`) as the shared key: Omeka S holds the archival object (files, full metadata, rights); Neo4j holds relationships; the map links each record card to its Omeka item, and Omeka items can link back to the map. The build can read Omeka's REST API. Decide whether data entry moves from the sheet to Omeka S.
4. **Spatial analysis without a spatial database (decided December 2026).** Layers live as GeoJSON files in `layers/`. QGIS is used to georeference and edit them, and the nightly build runs the spatial joins in Python (plain Python now, geopandas when needed, see ADR-11) and publishes the results as static files. **PostGIS is not needed** unless one of these becomes true: several people edit the same layers at once; datasets outgrow files (very large rasters or national census grids); the website needs live, user-drawn spatial queries; or a GIS specialist is available to own a database. GeoPackage layers load into PostGIS directly, so moving later costs little. If it happens, prefer Columbia-hosted infrastructure over free tiers that pause or delete inactive projects.
5. **Archive and ethnographic layers** (oral testimonies, migration pathways) as materials and consent allow.

## 4. Data gaps (as of December 2026)

- **Pathways:** 15 starter legs, all from public sources, marked for verification. Commodity movements lack shipment records and quantities; ownership chains are thin; **no migration pathways yet**.
- **Poland:** no Poland-specific source; the Germany → Poland leg is inferred from "Eastern Europe" in the sources.
- **Oral testimonies:** 2 public records (parliamentary and legal testimony). Ethnographic interviews are not included.
- **Spatial data:** no real layers yet. Five synthetic placeholders (Antilles soil, James River sampling, Port-la-Nouvelle site, Martinique population, Cameroon gap outline) and two layers marked missing (admin boundaries, Guadeloupe population). See `layers/layers.csv` for the source of each.

## 5. Governance

- **Public records only** in Página1 and Relationships. Material with personal information goes through the local scrubber first.
- **Demographic and exposure data** must be aggregated before publication; individual results, addresses or small-area counts that could identify people never go into the sheet or the map.
- **Community material** (interviews, field notes) needs consent for public use and may need restricted access rather than the public map.
- **Synthetic data:** placeholders are for building and testing only. Never cite their values; filter on `AreaLayer.status = 'real'` in analysis.
- **Ownership:** each service (GitHub repository, Google Sheet, Neo4j, and later Omeka S / PostGIS) should belong to a project or institutional account with at least two people who can access it.
