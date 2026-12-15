"""
relationships.py - read the Relationships tab: typed, directed links between places.

Página1 says which places a record mentions. The Relationships tab says what moved or acted
between them, in which direction and when. Each row is one leg:

  ID           optional; made up from the row if left blank (REL-001 is easier to talk about)
  Route        optional name that groups legs into one journey ("Kepone to Cameroon")
  Type         Commodity chain | Regulatory | Ownership | Migration
  What moved   optional, e.g. "Kepone 5%", "Curlone", "sale authorization"; shown on the map
  From, To     places, written like in Página1 ("Hopewell, Virginia, USA")
  Actors       optional, e.g. "Allied Chemical → Life Science Products"
  Start, End   when the movement happened (not when a document was written).
               "1966", "June 1963", "1966-1968" or "1966–68" (End is then filled in)
  Evidence     documented | testimony | inferred
  Record IDs   Página1 IDs that support the leg, separated by ";"
  Description  one or two sentences, shown on the map
  Found by, Reviewed by, Notes   internal; never published

A row with a problem is skipped with a warning; it never stops the map from publishing.
"""
from __future__ import annotations

import re

from pagina1 import parse_date

COLUMNS = ["ID", "Route", "Type", "What moved", "From", "To", "Actors", "Start", "End", "Evidence",
           "Record IDs", "Description", "Found by", "Reviewed by", "Notes"]

TYPES = {   # what the team writes -> internal key
    "commodity": "commodity", "commodity chain": "commodity", "commodity chains": "commodity", "trade": "commodity",
    "regulatory": "regulatory", "regulation": "regulatory", "regulatory relationship": "regulatory",
    "ownership": "ownership", "ownership chain": "ownership", "ownership chains": "ownership",
    "migration": "migration", "migration pathway": "migration", "migration pathways": "migration",
}
TYPE_LABELS = {"commodity": "Commodity chain", "regulatory": "Regulatory", "ownership": "Ownership",
               "migration": "Migration"}
EVIDENCE = {"documented", "testimony", "inferred"}
RANGE = re.compile(r"^\s*(\d{4})\s*[-–—]\s*(\d{2}|\d{4})\s*$")


def _norm(s: str) -> str:
    return " ".join(str(s or "").split())


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.casefold()).strip("-")[:24]


def _dates(start: str, end: str) -> tuple[str | None, str | None, str | None]:
    """(start, end, problem). Accepts a range written in Start."""
    m = RANGE.match(start)
    if m and not end:
        a, b = m.groups()
        b = a[:4 - len(b)] + b                       # 1966–68 -> 1968
        if int(b) < int(a):
            return None, None, f"the range '{start}' ends before it starts"
        return a, b, None
    s = parse_date(start) if start else None
    if start and s is None:
        return None, None, f"could not read Start '{start}' (use e.g. '1966', 'June 1963' or '1966-1968')"
    e = parse_date(end) if end else None
    if end and e is None:
        return None, None, f"could not read End '{end}'"
    if s and e and e < s:
        return None, None, f"End '{end}' is before Start '{start}'"
    return s, e, None


def convert(raw_rows: list[dict], doc_ids: set[str]) -> tuple[list[dict], list[str]]:
    """Sheet rows -> relationship dicts, and warnings for rows that were skipped or questionable."""
    rels, warnings, seen = [], [], set()
    for n, raw in enumerate(raw_rows, start=2):                 # row 1 is the header
        r = {c: _norm(raw.get(c, "")) for c in COLUMNS}
        if not any(r[c] for c in ("From", "To", "Type")):
            continue                                            # blank row
        tag = f"Relationships row {n}" + (f" ({r['ID']})" if r["ID"] else "")
        kind = TYPES.get(r["Type"].casefold())
        problems = []
        if not kind:
            problems.append(f"Type '{r['Type']}' isn't one of: Commodity chain, Regulatory, Ownership, Migration")
        if not r["From"] or not r["To"]:
            problems.append("needs both From and To")
        elif r["From"].casefold() == r["To"].casefold():
            problems.append("From and To are the same place")
        start, end, date_problem = _dates(r["Start"], r["End"])
        if date_problem:
            problems.append(date_problem)
        elif not start:
            problems.append("needs a Start date (when the movement happened)")
        evidence = r["Evidence"].casefold() or "inferred"
        if evidence not in EVIDENCE:
            problems.append(f"Evidence '{r['Evidence']}' isn't one of: documented, testimony, inferred")
        if problems:
            warnings.append(f"{tag} skipped: " + "; ".join(problems) + ".")
            continue
        ids = [i.strip() for i in re.split(r"[;,]", r["Record IDs"]) if i.strip()]
        unknown = [i for i in ids if i not in doc_ids]
        if unknown:
            warnings.append(f"{tag}: Record IDs not found in Página1 (ignored): {', '.join(unknown)}.")
            ids = [i for i in ids if i in doc_ids]
        if not ids and evidence != "inferred":
            warnings.append(f"{tag}: marked '{evidence}' but no Record ID supports it.")
        rid = r["ID"] or f"REL-{kind}-{_slug(r['From'])}-{_slug(r['To'])}-{start[:4]}"
        if rid in seen:
            warnings.append(f"{tag} skipped: the ID {rid} is used twice.")
            continue
        seen.add(rid)
        actors = [a.strip() for a in re.split(r"\s*(?:→|->|>)\s*", r["Actors"]) if a.strip()] if r["Actors"] else []
        rels.append({
            "id": rid, "route": r["Route"] or None, "type": kind, "from": r["From"], "to": r["To"],
            "actors": r["Actors"] or None, "actor_from": actors[0] if len(actors) == 2 else None,
            "actor_to": actors[1] if len(actors) == 2 else None,
            "start": start, "end": end, "start_year": int(start[:4]), "end_year": int(end[:4]) if end else None,
            "evidence": evidence, "record_ids": ids, "description": r["Description"] or None,
            "what_moved": r["What moved"] or None,
            "found_by": r["Found by"] or None, "reviewed_by": r["Reviewed by"] or None,   # internal only
            "notes": r["Notes"] or None,                                                  # internal only
        })
    return rels, warnings
