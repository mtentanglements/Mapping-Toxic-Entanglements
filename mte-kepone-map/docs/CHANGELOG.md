# Changes

## v6 (December 2026): MapLibre and area layers

- **Map engine:** the custom canvas renderer is replaced by MapLibre GL JS 5 (globe and flat views) with an OpenFreeMap basemap, plus a plain Natural Earth backup if the tiles can't load. The panels, timeline, evidence views and pathway navigator work as before.
- **Area layers (GIS):** new `layers/` folder and catalog (`layers/layers.csv`). The build checks each layer, does the spatial join (which places fall in or near which zones), and publishes the layers and `layers.json`. The map has a Layers panel; clicking a place lists its layers, and clicking a feature shows its values.
- **Synthetic placeholders:** five layers with invented values (Antilles soil, James River sampling, Port-la-Nouvelle site, Martinique population, Cameroon no-data outline) and two marked missing. All are labelled on the map, in the graph and in the run summary. See `layers/README.md` to replace them.
- **Graph:** new `(:AreaLayer)` nodes and `(:Site)-[:WITHIN|NEAR]->(:AreaLayer)` links.
- **Relationships tab:** new optional columns *What moved* (shown on the map) and *Reviewed by* (internal).
- **Neo4j:** supports the optional `NEO4J_DATABASE` secret (newer Aura databases are named after the instance).
- **No change to the sheet or the other secrets.** Página1, Relationships and Places are read exactly as in v5. No new Python packages.
