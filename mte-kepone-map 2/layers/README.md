# Area layers: what the map needs, and how to add it

The map's area layers (contamination zones, sampling points, population grids, gaps) are files in this folder. The catalog, `layers.csv`, lists every layer the platform expects. It says which columns each one needs, how it's coloured, its **status** and **where the real data comes from**.

## Status: real, synthetic, missing

| Status | What it means | On the map |
|---|---|---|
| `real` | Real data from a named source | Shown as is |
| `synthetic` | **A placeholder with invented values and shapes**, made by `scripts/make_synthetic_layers.py` so the platform can be built and tested before the data arrives | Dashed outlines, a **SYNTHETIC** tag, a note at the top of the map, and "Synthetic" in the Layers panel and in place panels |
| `missing` | Planned but no file yet | Listed in the Layers panel as **Needed**, with where to get it |

Synthetic layers have exactly the file name, geometry type and columns the real layer must have. Open one in QGIS to see what is expected.

**Never use a synthetic layer for analysis or quote its numbers.** In the Neo4j graph each layer is an `(:AreaLayer)` with `status`. Queries about real exposure should filter on `status = 'real'`.

## The layers today (December 2026)

| Layer | Status | Real source to get |
|---|---|---|
| `antilles_soil`: chlordecone in soil, Guadeloupe and Martinique | synthetic | Guadeloupe: chlordecone agricultural zones (data.gouv.fr). Martinique: soil map on geomartinique.fr (ask DAAF / DEAL Martinique for the file) |
| `james_river_kepone`: Kepone sampling, James River | synthetic | VIMS 2017 Kepone report station tables; Virginia DEQ fish-tissue data |
| `port_la_nouvelle_site`: former formulation site | synthetic | Site outline from the cadastre or the local investigation (MTE-FR-104) |
| `martinique_population`: population grid | synthetic | INSEE 200 m gridded population (Filosofi) |
| `cameroon_gap`: no public contamination data, Moungo | synthetic outline | Stays a "no data" area until a study publishes sampling locations |
| `admin_boundaries`: departments, counties, regions | missing | geoBoundaries ADM1/ADM2 (CC BY 4.0) |
| `guadeloupe_population` | missing | INSEE commune populations (the 200 m grid doesn't cover Guadeloupe) |

## Replacing a placeholder with real data (QGIS)

1. **Get the source data** listed in `layers.csv` (column `real_source`). Note its licence and date.
2. **Open it in QGIS.**
   - A shapefile or GeoPackage: drag it in.
   - A table of coordinates (e.g. sampling stations): *Layer → Add Layer → Add Delimited Text Layer*, with X = longitude, Y = latitude.
   - A scanned or PDF map: *Layer → Georeferencer*. Place at least 4 control points on landmarks you can find on the basemap, then trace the zones as polygons in a new layer.
3. **Make the columns match the catalog** (`required_fields`). For example, `antilles_soil` needs `zone_id`, `level`, `survey_year`, `source`, and `level` must be one of `high`, `medium`, `low`, `not detected`. Use the *Field Calculator* to rename or recode. Put the citation in `source`.
4. **Export:** right-click the layer → *Export → Save Features As…*
   - Format: **GeoJSON**
   - CRS: **EPSG:4326 – WGS 84**
   - File name: the one in the catalog (e.g. `antilles_soil.geojson`), saved over the placeholder in this folder.
   - Under *Layer options*, set COORDINATE_PRECISION to 5 to keep the file small.
5. **In `layers.csv`**, change the layer's `status` from `synthetic` to `real`, and update `real_source` and `licence` if needed.
6. **Commit** the two files on GitHub and run the workflow. The run summary says whether the layer passed its checks. A layer with a problem (wrong CRS, missing columns) is left off the map with a message that names the fix, and the rest of the map still publishes.

`make_synthetic_layers.py` never overwrites a layer whose status isn't `synthetic`.

## Adding a new layer

Add a row to `layers.csv`, then put the file in this folder.

| Column | What to write |
|---|---|
| `id` | Short name, letters and `_` only; the file is usually `<id>.geojson` |
| `title` | What readers see |
| `status` | `real`, `synthetic` or `missing` |
| `kind` | `zones` (areas), `points` (samples), `grid` (population-style cells) or `gap` (an area with no public data) |
| `geometry` | `Polygon` or `Point` |
| `file` | The GeoJSON file name |
| `value_field` | The column that sets the colour (e.g. `level`, `kepone_ppm`) |
| `unit` | Unit shown with values |
| `colors` | Classes (`high:#b91c1c; low:#fdba74`, most severe first) or a number ramp (`0:#fde68a; 2:#7c2d12`) |
| `show_at_start` | `yes` to switch it on when the map opens |
| `required_fields` | Columns every feature must have, separated by `;` |
| `real_source`, `what_to_get`, `licence` | Shown on the map under the layer's "i" button, so readers and researchers know where the data comes from or what is still needed |

## Rules for what can go on the public map

- **Aggregated data only** for people: population or health counts per grid cell, commune or district. Never addresses, individual results or small counts that could identify someone.
- **Cite every feature** in its `source` column.
- **Show gaps rather than hide them.** If there is no public data for an area, use a `gap` layer instead of leaving it blank.

## How places are joined to layers

Each run checks which places from Página1 and the Relationships tab fall **inside** or **near** each layer, and stores the result in the graph as `(:Site)-[:WITHIN|NEAR]->(:AreaLayer)`. The map shows the same result in a place's panel. "Near" means within:

- 35 km for a region (e.g. Martinique);
- 6 km for a city or town;
- 3 km for a smaller site.

A country's centre point is only matched if it falls inside a zone, since it says little about where things happened.
