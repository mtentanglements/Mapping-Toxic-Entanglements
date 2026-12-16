"""
graph.py - keep the Neo4j graph in step with the sheet; the map is then built from the graph.

The sheet is the source of truth. Each run:
  1. creates or updates a Document for every row (matched by ID), with its Organization (creator),
     the Sites (places) it covers and, for regulations, a Regulation node
  2. removes Documents whose row was deleted from the sheet
  3. removes Organizations, Sites and Regulations that no record mentions any more
  4. replaces the typed links between places from the Relationships tab:
       (:Site)-[:COMMODITY_CHAIN | REGULATORY_LINK | OWNERSHIP_CHAIN | MIGRATION_PATHWAY {id, ...}]->(:Site)
     and, for ownership rows that name two actors,
       (:Organization)-[:OWNS {id}]->(:Organization), each (:Organization)-[:BASED_IN]->(:Site)
  5. replaces the area layers and the spatial join (from layers/, see area_layers.py):
       (:AreaLayer {id, title, status, kind, synthetic})
       (:Site)-[:WITHIN | NEAR {features, km, summary}]->(:AreaLayer)
     A layer with status 'synthetic' is a placeholder: queries about real exposure should filter
     on AreaLayer.status = 'real'.
After writing, everything the map draws (records, places, pathway legs, area links) is read back from
the graph, so the public map always shows what is in Neo4j. Nothing in the sheet is ever changed by this.
"""
from __future__ import annotations

# ---------- setup ----------
CONSTRAINTS = [
    "CREATE CONSTRAINT document_id IF NOT EXISTS FOR (d:Document) REQUIRE d.id IS UNIQUE",
    "CREATE CONSTRAINT site_name IF NOT EXISTS FOR (s:Site) REQUIRE s.name IS UNIQUE",
    "CREATE CONSTRAINT org_name IF NOT EXISTS FOR (o:Organization) REQUIRE o.name IS UNIQUE",
    "CREATE CONSTRAINT regulation_id IF NOT EXISTS FOR (g:Regulation) REQUIRE g.id IS UNIQUE",
    "CREATE CONSTRAINT area_layer_id IF NOT EXISTS FOR (a:AreaLayer) REQUIRE a.id IS UNIQUE",
]

# ---------- records: one Document per Página1 row, with its creator, places and regulation ----------
UPSERT_DOCUMENT = """
MERGE (d:Document {id: $id})
SET d += $props
WITH d
OPTIONAL MATCH (d)-[old:COVERS|CREATED_BY]->()
DELETE old
WITH DISTINCT d
MERGE (o:Organization {name: $creator})
MERGE (d)-[:CREATED_BY]->(o)
WITH d
UNWIND $sites AS site
MERGE (s:Site {name: site.name})
SET s.site_type = site.site_type, s.lat = site.lat, s.lon = site.lon,
    s.coordinate_note = site.coordinate_note
MERGE (d)-[c:COVERS]->(s)
SET c.role = site.role
"""

UPSERT_REGULATION = """
MATCH (d:Document {id: $id})
MERGE (g:Regulation {id: $id})
SET g.title = $title, g.date = $date, g.date_precision = $date_precision,
    g.start_year = $start_year, g.review_status = 'approved', g.category = 'regulation'
WITH g, d
OPTIONAL MATCH (g)-[old:ISSUED_BY|REGULATES|DOCUMENTED_IN]->()
DELETE old
WITH DISTINCT g, d
MATCH (o:Organization {name: $creator})
MATCH (s:Site {name: $jurisdiction})
MERGE (g)-[:DOCUMENTED_IN]->(d)
MERGE (g)-[:ISSUED_BY]->(o)
MERGE (g)-[r:REGULATES]->(s)
SET r.start_date = $date, r.date_precision = $date_precision, r.certainty = 'documented',
    r.category = 'regulation', r.source_ids = [$id], r.review_status = 'approved'
"""

# ---------- pathways: typed links between places, replaced as a whole each run ----------
REL_TYPES = {"commodity": "COMMODITY_CHAIN", "regulatory": "REGULATORY_LINK",
             "ownership": "OWNERSHIP_CHAIN", "migration": "MIGRATION_PATHWAY"}
REL_PROPS = ("id", "route", "type", "what_moved", "actors", "start", "end", "start_year", "end_year", "evidence",
             "record_ids", "description", "found_by", "reviewed_by", "notes")
CLEAR_RELS = ("MATCH ()-[r:COMMODITY_CHAIN|REGULATORY_LINK|OWNERSHIP_CHAIN|MIGRATION_PATHWAY|OWNS|BASED_IN]->() "
              "DELETE r")
UPSERT_REL = """
MERGE (a:Site {name: $a.name})
SET a.site_type = coalesce(a.site_type, $a.site_type), a.lat = coalesce(a.lat, $a.lat), a.lon = coalesce(a.lon, $a.lon)
MERGE (b:Site {name: $b.name})
SET b.site_type = coalesce(b.site_type, $b.site_type), b.lat = coalesce(b.lat, $b.lat), b.lon = coalesce(b.lon, $b.lon)
CREATE (a)-[r:%s]->(b)
SET r = $props
"""
UPSERT_OWNS = """
MATCH (a:Site {name: $a}), (b:Site {name: $b})
MERGE (oa:Organization {name: $oa})
MERGE (ob:Organization {name: $ob})
MERGE (oa)-[:BASED_IN]->(a)
MERGE (ob)-[:BASED_IN]->(b)
CREATE (oa)-[:OWNS {id: $id, start: $start, end: $end, evidence: $evidence, record_ids: $record_ids}]->(ob)
"""

# ---------- area layers and the spatial join, replaced as a whole each run ----------
CLEAR_AREAS = "MATCH (a:AreaLayer) DETACH DELETE a"
UPSERT_LAYER = """
MERGE (a:AreaLayer {id: $id})
SET a.title = $title, a.status = $status, a.kind = $kind, a.synthetic = ($status = 'synthetic'),
    a.real_source = $real_source, a.features = $features
"""
UPSERT_AREA = """
MATCH (s:Site {name: $site}), (a:AreaLayer {id: $layer})
CREATE (s)-[r:%s]->(a)
SET r.features = $features, r.km = $km, r.summary = $summary
"""

# ---------- cleanup and read-back ----------
CLEANUP = [
    "MATCH (d:Document) WHERE NOT d.id IN $ids DETACH DELETE d",
    "MATCH (g:Regulation) WHERE NOT (g)-[:DOCUMENTED_IN]->() DETACH DELETE g",
    "MATCH (o:Organization) WHERE NOT (o)--() DELETE o",
    "MATCH (s:Site) WHERE NOT (s)--() DELETE s",
]
COUNTS = ("MATCH (n) WHERE n:Document OR n:Site OR n:Organization OR n:Regulation OR n:AreaLayer "
          "RETURN labels(n)[0] AS label, count(*) AS n ORDER BY label")
COUNT_LINKS = ("MATCH ()-[r:COMMODITY_CHAIN|REGULATORY_LINK|OWNERSHIP_CHAIN|MIGRATION_PATHWAY]->() "
               "RETURN count(r) AS n")
DOCS_QUERY = """
MATCH (d:Document)
WHERE coalesce(d.needs_scrub, false) = false AND coalesce(d.review_status, 'approved') = 'approved'
OPTIONAL MATCH (d)-[c:COVERS]->(s:Site)
OPTIONAL MATCH (d)-[:CREATED_BY]->(o:Organization)
WITH d, o, collect(DISTINCT {name: s.name, role: c.role}) AS sites
RETURN d AS doc, o.name AS creator, sites,
       EXISTS { MATCH (:Regulation {id: d.id}) } AS is_regulation
"""
SITES_QUERY = "MATCH (s:Site) RETURN s"
PATHS_QUERY = """
MATCH (a:Site)-[r:COMMODITY_CHAIN|REGULATORY_LINK|OWNERSHIP_CHAIN|MIGRATION_PATHWAY]->(b:Site)
RETURN properties(r) AS props, a, b
"""
AREAS_QUERY = """
MATCH (s:Site)-[r:WITHIN|NEAR]->(l:AreaLayer)
RETURN s.name AS site, l.id AS layer, l.title AS title, l.status AS status, type(r) AS rel,
       r.km AS km, r.features AS features, r.summary AS summary
"""


# ---------- what only the graph can answer ----------
# Kepone's movement: trade, ownership and migration (regulatory links are authority, not movement).
MOVES = "COMMODITY_CHAIN|OWNERSHIP_CHAIN|MIGRATION_PATHWAY"
# Every chain of 1 to 6 legs that never revisits a place and never goes back in time
# (each leg starts in or after the year the previous one started).
# Cypher has no built-in "distinct list", so the reduce() keeps the query free of plugins (AuraDB Free has none).
CHAINS_QUERY = f"""
MATCH p = (a:Site)-[:{MOVES}*1..6]->(b:Site)
WHERE a <> b
  AND size(nodes(p)) = size(reduce(seen = [], n IN nodes(p) | CASE WHEN n IN seen THEN seen ELSE seen + n END))
WITH a, b, p, relationships(p) AS rels
WHERE all(i IN range(0, size(rels) - 2)
          WHERE coalesce(rels[i + 1].start_year, 9999) >= coalesce(rels[i].start_year, -9999))
RETURN a.name AS origin, b.name AS reached, length(p) AS steps,
       [n IN nodes(p) | n.name] AS places, [r IN rels | r.id] AS legs, [r IN rels | type(r)] AS kinds
"""
# How many movement legs arrive at and leave each place, and how many regulatory links touch it.
HUBS_QUERY = f"""
MATCH (s:Site)
OPTIONAL MATCH (s)<-[i:{MOVES}]-(:Site)
WITH s, count(i) AS inbound
OPTIONAL MATCH (s)-[o:{MOVES}]->(:Site)
WITH s, inbound, count(o) AS outbound
OPTIONAL MATCH (s)-[g:REGULATORY_LINK]-(:Site)
RETURN s.name AS site, inbound, outbound, count(g) AS regulatory
"""


def _read_insights(driver, db) -> dict:
    """Chains (where kepone went next, counting indirect steps) and hubs (places that pass it on)."""
    best: dict[tuple, dict] = {}
    for r in driver.execute_query(CHAINS_QUERY, database_=db).records:
        key = (r["origin"], r["reached"])
        if key not in best or r["steps"] < best[key]["steps"]:      # keep the shortest chain per pair
            best[key] = {"reached": r["reached"], "steps": r["steps"], "places": list(r["places"]),
                         "legs": list(r["legs"]), "kinds": list(r["kinds"])}
    chains: dict[str, list] = {}
    for (origin, _), c in sorted(best.items(), key=lambda kv: (kv[0][0], kv[1]["steps"], kv[1]["reached"])):
        chains.setdefault(origin, []).append(c)
    through: dict[str, int] = {}          # how many chains pass THROUGH a place (not start or end there)
    for c in best.values():
        for name in c["places"][1:-1]:
            through[name] = through.get(name, 0) + 1
    hubs = []
    for r in driver.execute_query(HUBS_QUERY, database_=db).records:
        name = r["site"]
        if not (r["inbound"] or r["outbound"] or r["regulatory"]):
            continue
        hubs.append({"site": name, "inbound": r["inbound"], "outbound": r["outbound"],
                     "regulatory": r["regulatory"], "reach": len(chains.get(name, [])),
                     "through": through.get(name, 0), "relay": bool(r["inbound"] and r["outbound"])})
    hubs.sort(key=lambda h: (-h["through"], -h["reach"], -(h["inbound"] + h["outbound"]), h["site"]))
    return {"available": True, "source": "Neo4j", "chains": chains, "hubs": hubs}


def _safe_insights(driver, db) -> dict:
    """A failed analysis must not block publishing: the map simply hides the chain feature."""
    try:
        return _read_insights(driver, db)
    except Exception as e:  # noqa: BLE001 (any driver or query error)
        return {"available": False, "error": f"{type(e).__name__}: {e}"}


def _write(session, query: str, **params) -> None:
    session.execute_write(lambda tx: tx.run(query, **params).consume())


def _write_records(session, records: list[dict]) -> None:
    for rec in records:
        _write(session, UPSERT_DOCUMENT, id=rec["id"], props=rec["props"], creator=rec["creator"], sites=rec["sites"])
        if rec["regulation"]:
            p = rec["props"]
            _write(session, UPSERT_REGULATION, id=rec["id"], title=p["title"], date=p["date"],
                   date_precision=p["date_precision"], start_year=p["start_year"],
                   creator=rec["creator"], jurisdiction=rec["jurisdiction"])


def _write_pathways(session, legs: list[dict]) -> None:
    session.run(CLEAR_RELS).consume()
    for leg in legs:
        props = {k: leg[k] for k in REL_PROPS if leg.get(k) is not None}
        _write(session, UPSERT_REL % REL_TYPES[leg["type"]], a=leg["from_site"], b=leg["to_site"], props=props)
        if leg["type"] == "ownership" and leg.get("actor_from") and leg.get("actor_to"):
            _write(session, UPSERT_OWNS, a=leg["from_site"]["name"], b=leg["to_site"]["name"],
                   oa=leg["actor_from"], ob=leg["actor_to"], id=leg["id"], start=leg["start"], end=leg["end"],
                   evidence=leg["evidence"], record_ids=leg["record_ids"])


def _write_areas(session, layer_meta: dict, areas: dict) -> None:
    session.run(CLEAR_AREAS).consume()
    for layer in layer_meta.get("layers", []):
        if layer["status"] in ("real", "inferred", "synthetic"):   # missing or broken layers have no data
            _write(session, UPSERT_LAYER, id=layer["id"], title=layer["title"], status=layer["status"],
                   kind=layer["kind"], real_source=layer["real_source"], features=layer["features"])
    for site, hits in areas.items():
        for h in hits:
            rel_type = "WITHIN" if h["match"] == "within" else "NEAR"
            _write(session, UPSERT_AREA % rel_type, site=site, layer=h["layer"],
                   features=h["features"], km=h["km"], summary=h["summary"])


def _clean_up_and_count(session, record_ids: list[str]) -> dict:
    for query in CLEANUP:
        session.run(query, ids=record_ids).consume()
    counts = {row["label"]: row["n"] for row in session.run(COUNTS).data()}
    n_links = session.run(COUNT_LINKS).single()["n"]
    if n_links:
        counts["typed links"] = n_links
    return counts


def _read_legs(driver, db) -> list[dict]:
    return [{**r["props"], "from_site": dict(r["a"]), "to_site": dict(r["b"])}
            for r in driver.execute_query(PATHS_QUERY, database_=db).records]


def _read_areas(driver, db, layer_order: list[str]) -> dict:
    """Area links per place, in the Layers tab's order (as the map lists them)."""
    rank = {lid: i for i, lid in enumerate(layer_order)}
    out: dict[str, list[dict]] = {}
    for r in driver.execute_query(AREAS_QUERY, database_=db).records:
        out.setdefault(r["site"], []).append({
            "layer": r["layer"], "title": r["title"], "status": r["status"],
            "match": "within" if r["rel"] == "WITHIN" else "near",
            "km": r["km"], "features": r["features"], "summary": r["summary"]})
    for hits in out.values():
        hits.sort(key=lambda h: rank.get(h["layer"], len(rank)))
    return out


def sync_and_read(uri: str, user: str, password: str, records: list[dict],
                  legs: list[dict] | None = None, layer_meta: dict | None = None,
                  areas: dict | None = None) -> dict:
    """Write everything to the graph, then read back everything the map draws.
    Returns {docs, sites, legs, areas, insights, counts}."""
    import os
    from neo4j import GraphDatabase

    if not records:
        raise ValueError("no records to import; refusing to empty the graph")
    db = os.getenv("NEO4J_DATABASE") or None      # newer Aura databases are named after the instance

    with GraphDatabase.driver(uri, auth=(user, password)) as driver:
        driver.verify_connectivity()
        with driver.session(database=db) as session:
            for constraint in CONSTRAINTS:
                session.run(constraint).consume()
            _write_records(session, records)
            _write_pathways(session, legs or [])
            _write_areas(session, layer_meta or {}, areas or {})
            counts = _clean_up_and_count(session, [r["id"] for r in records])

        docs = [{"doc": dict(r["doc"]), "creator": r["creator"], "sites": r["sites"], "is_regulation": r["is_regulation"]}
                for r in driver.execute_query(DOCS_QUERY, database_=db).records]
        sites = {dict(r["s"])["name"]: dict(r["s"]) for r in driver.execute_query(SITES_QUERY, database_=db).records}
        layer_order = [layer["id"] for layer in (layer_meta or {}).get("layers", [])]
        return {"docs": docs, "sites": sites, "legs": _read_legs(driver, db),
                "areas": _read_areas(driver, db, layer_order),
                "insights": _safe_insights(driver, db), "counts": counts}
