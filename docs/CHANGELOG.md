# Changes

## v7.3 (December 2026): the graph answers questions

- **Follow the chain.** Each run asks Neo4j for every chain of movement (trade, ownership, migration) of up to six legs that never revisits a place and never goes back in time. The map's place panel now shows where kepone went next from that place and where it came from, counting indirect steps (United States → Germany → Poland). "Follow on map" draws only that place's chains.
- **Relay points.** The graph also counts legs in and out of each place. Places that receive kepone and pass it on (today Germany and Port-la-Nouvelle) get a ring on the map and a note in their panel.
- Results are saved in `data/graph.json`. If the analysis fails, the run still publishes and the map hides the feature; without Neo4j (`--no-graph`) the feature is hidden too.
- Map labels: "Inferred boundary" only, the prototype tag is gone, and the Pathways button's icon draws itself on load.

## v7.2 (December 2026): the map is built from the graph

- Each run writes the sheet into Neo4j, then builds the map from what it reads back: records, places, pathway legs and area links. The graph is now the source the public map comes from.
- If Neo4j can't be reached, the map is not redeployed: the last good version stays online, the sheet's Check results are still updated, and the run summary explains how to resume the database.
- Layer status **inferred** ("Inferred boundary" on the map) for outlines the project draws itself; links in layer info are clickable; the INSEE download is retried.

## v7 (December 2026): layers from the sheet

- **Layers tab in the sheet** replaces `layers/layers.csv`. Each row points to a download link, a data.gouv.fr dataset page, a file in the shared Drive folder (`drive:<name>`) or a repository file; several sources can be joined with ` | `.
- **The build downloads and converts** GeoJSON, zipped shapefiles, GeoPackage, CSV (latitude/longitude, or INSEE grid-cell IDs) and KML, from any coordinate system, with optional Keep only and Rename columns. No one converts files by hand any more.
- **Check result (automatic)** column written next to every row of Página1, Relationships and Layers on every run, including runs that stop.
- **Real layers:** Guadeloupe chlordecone zones (DEAL Guadeloupe, 2005), Martinique population (INSEE 200 m grid) and administrative boundaries (geoBoundaries). The Antilles soil placeholder now covers Martinique only; the Cameroon gap is a real "no public data" outline, no longer counted as synthetic.
- **New layer kind `boundaries`** (outlines only).
- **Map page (v6.1):** collapsed panels shrink to their title, the Pathways switch stays in place while the evidence views scroll, larger collapse arrows, opens on All time.
- New Python packages for the build: `pyproj` (coordinate systems), `requests` and `py7zr` (INSEE ships .7z archives).
- **Privacy guard:** a layer publishes only its *Columns to show*; without that list, columns that look like personal information (names, addresses…) are held back automatically. Large layers are simplified (about 5 m) so the map stays fast; Check result shows the range of the Colour by column.

## v6 (December 2026): MapLibre and area layers

- **Map engine:** the custom canvas renderer is replaced by MapLibre GL JS 5 (globe and flat views) with an OpenFreeMap basemap, plus a plain Natural Earth backup if the tiles can't load. The panels, timeline, evidence views and pathway navigator work as before.
- **Area layers (GIS):** new `layers/` folder and catalog (`layers/layers.csv`). The build checks each layer, does the spatial join (which places fall in or near which zones), and publishes the layers and `layers.json`. The map has a Layers panel; clicking a place lists its layers, and clicking a feature shows its values.
- **Synthetic placeholders:** five layers with invented values (Antilles soil, James River sampling, Port-la-Nouvelle site, Martinique population, Cameroon no-data outline) and two marked missing. All are labelled on the map, in the graph and in the run summary. See `layers/README.md` to replace them.
- **Graph:** new `(:AreaLayer)` nodes and `(:Site)-[:WITHIN|NEAR]->(:AreaLayer)` links.
- **Relationships tab:** new optional columns *What moved* (shown on the map) and *Reviewed by* (internal).
- **Neo4j:** supports the optional `NEO4J_DATABASE` secret (newer Aura databases are named after the instance).
- **No change to the sheet or the other secrets.** Página1, Relationships and Places are read exactly as in v5. No new Python packages.
