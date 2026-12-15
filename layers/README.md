# Area layers

The map's area layers (contamination zones, sampling points, population grids, boundaries, gaps) are listed in the **Layers tab of the Google Sheet**, one row per layer. Each row says where the data is; every night the build downloads it, converts it to the map's format, checks it, and writes the result in the row's **Check result (automatic)** column. Nobody needs to convert files or use GitHub to add a layer.

The **Metadata tab** of the sheet explains every column. This folder only holds:

- the synthetic placeholders (`martinique_soil`, `james_river_kepone`, `port_la_nouvelle_site`) and the hand-drawn Cameroon gap outline, which rows in the Layers tab point to with `layers/<file>`;
- `layers.csv`, a copy of the Layers tab used only when the sheet has none (for example when testing on a computer).

## Adding or updating a layer

1. **Find the data**, as a download link or a file. These formats work as they are: GeoJSON, a zipped shapefile (with its .dbf and .prj), GeoPackage, CSV with `latitude` and `longitude` columns, KML (e.g. from Google My Maps).
2. **No public link?** Upload the file to the shared Drive folder **MTE layers** and write `drive:<file name>` in Source.
3. **Add a row to the Layers tab**, or change Source on an existing row, and set Status:
   - `real` for real data;
   - `synthetic` for a placeholder;
   - `needed` when there's no data yet.

   To replace a placeholder, put the real Source on its row and set Status to `real`.
4. **Read Check result** the next morning, or after Actions → Publish map → Run workflow. It says OK or what to fix, and lists the columns the data has; use those in Colour by and Rename columns.

## When the data isn't ready to use

- **A table in a PDF report** (e.g. sampling stations): type it into a CSV with latitude and longitude columns, then upload the CSV.
- **A scanned or PDF map:** georeference it in QGIS (Layer → Georeferencer), trace the zones as polygons, and export as GeoJSON. Then upload it.
- **Rasters** (GeoTIFF, satellite images): not supported yet. Turn them into zones in QGIS first.
- **Very large national files:** use Keep only to cut them down, e.g. `idcar_200m starts with CRS5490` keeps Martinique from the national INSEE grid. What ends up on the map should stay under about 20 MB.
- **Downloads behind a login or an "I accept" page** can't be fetched automatically: download the file and put it in the Drive folder.

## Rules for the public map

- **People data must be aggregated:** counts per grid cell or commune, never individuals or addresses.
- **Credit every layer** in Where it comes from and Licence.
- **Show gaps rather than hide them:** use a `gap` layer for an area with no public data.
- **Synthetic layers are for building and testing only.** Never quote their values. In the graph, filter on `AreaLayer.status = 'real'`.

## How places are joined to layers

Each run checks which places from Página1 and the Relationships tab fall **inside** or **near** each layer, and stores it in the graph as `(:Site)-[:WITHIN|NEAR]->(:AreaLayer)`. The map shows it in a place's panel.

"Near" means within:

- 35 km for a region;
- 6 km for a city or town;
- 3 km for a smaller site.

A country's centre point, and any boundaries layer, only count when the place is inside.
