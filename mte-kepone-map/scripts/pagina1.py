"""
pagina1.py - read a CSV exported from the Página1 tab and convert it to the import format.

Página1 is where researchers work, in their own style ("July 24, 2009", "Brazil; United States",
"Contamination/Embodiment"). Places are free text separated by ';' (write cities as
"City, Region, Country"). This turns each row into the fields the graph import expects, and
reports every interpretation it made so nothing changes silently.

Columns it reads (matched by name, any order; colons and capitals ignored):
  ID, Title, Node, Creator, Date, Passage, Register, Description and significance, Link URL
Optional columns, used if present:
  Language, Contains PII, Rights, End date, Date certainty, Chlordecone finding, Notes, Entered by
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from urllib.parse import parse_qs, urlparse

MONTHS = {
    # English
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7,
    "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9,
    "oct": 10, "nov": 11, "dec": 12,
    # Portuguese
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6, "julho": 7,
    "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
    # French
    "janvier": 1, "fevrier": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6, "juillet": 7,
    "aout": 8, "septembre": 9, "octobre": 10, "novembre": 11, "decembre": 12,
}
SYNONYMS = {"import": "Import/Export", "export": "Import/Export", "imports": "Import/Export"}
COLUMNS = {
    "id": "id", "title": "title", "node": "node", "creator": "creator", "date": "date",
    "passage": "passage", "register": "register", "description and significance": "description",
    "description": "description", "link url": "link_url", "file/link": "file_link",
    "language": "language", "contains pii": "contains_pii", "rights": "rights", "end date": "end_date",
    "date certainty": "date_certainty", "chlordecone finding": "chlordecone_finding",
    "notes": "notes", "entered by": "entered_by",
}
OUT_COLUMNS = ["id", "title", "language", "node_1", "node_2", "node_3", "creator", "date", "end_date",
               "date_certainty", "passage", "passage_2", "register", "description", "chlordecone_finding",
               "contains_pii", "file_type", "link", "file_name", "rights", "notes", "entered_by"]


def _key(header: str) -> str:
    return " ".join(header.replace(":", " ").lower().split())


def _plain(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def is_pagina1(header: list[str]) -> bool:
    keys = {_key(h) for h in header}
    return "id" not in header and ("link url" in keys or "file/link" in keys or "description and significance" in keys)


def parse_date(text: str) -> str | None:
    """Return YYYY, YYYY-MM or YYYY-MM-DD (only as precise as written), or None."""
    t = _plain(text).replace(",", " ").replace(".", " ").strip()
    t = re.sub(r"\b(\d{1,2})(st|nd|rd|th|o|er|re)\b", r"\1", t)
    t = re.sub(r"\bde\b", " ", t)
    t = " ".join(t.split())
    if re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", t):
        return t
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", t)          # Brazilian/French style: day/month/year
    if m:
        d, mo, y = map(int, m.groups())
        return f"{y:04d}-{mo:02d}-{d:02d}" if 1 <= mo <= 12 and 1 <= d <= 31 else None
    words = t.split()
    nums = [w for w in words if w.isdigit()]
    months = [MONTHS[w] for w in words if w in MONTHS]
    years = [int(n) for n in nums if len(n) == 4]
    days = [int(n) for n in nums if len(n) <= 2]
    if len(years) != 1 or len(months) > 1:
        return None
    y = years[0]
    if not months:
        return f"{y:04d}" if not days else None
    if not days:
        return f"{y:04d}-{months[0]:02d}"
    return f"{y:04d}-{months[0]:02d}-{days[0]:02d}" if 1 <= days[0] <= 31 else None


def detect_language(title: str) -> str:
    first = re.split(r"\s+/\s+|\s+or\s+", title)[0]
    words = re.findall(r"[\wçãõáéíóúâêôàè'’]+", first.lower())
    pt = sum(w in {"de", "da", "do", "das", "dos", "em", "para", "lei", "decreto", "nº", "e", "ou", "com",
                   "federal", "nacional", "pesquisa", "vão", "mais", "outro"} for w in words)
    pt += 2 * bool(re.search(r"[ãõç]", first.lower()))
    fr = sum(w in {"le", "la", "les", "des", "du", "sur", "et", "aux", "une", "un", "rapport"} for w in words)
    fr += sum(w.startswith(("l'", "l’", "d'", "d’")) for w in words)
    en = sum(w in {"the", "of", "and", "on", "in", "a", "to", "report"} for w in words)
    best = max((pt, "pt"), (fr, "fr"), (en, "en"))
    return best[1] if best[0] > 0 else ""


def unwrap_link(url: str) -> str:
    url = url.strip()
    p = urlparse(url)
    if "google." in p.netloc and p.path == "/url":
        real = parse_qs(p.query).get("url") or parse_qs(p.query).get("q")
        if real:
            return real[0]
    return url


def match(value: str, allowed: list[str], cutoff: float) -> str | None:
    if not value:
        return None
    lower = {a.lower(): a for a in allowed}
    if value.lower() in lower:
        return lower[value.lower()]
    if value.lower() in SYNONYMS and SYNONYMS[value.lower()] in allowed:
        return SYNONYMS[value.lower()]
    hit = difflib.get_close_matches(value.lower(), list(lower), n=1, cutoff=cutoff)
    return lower[hit[0]] if hit else None


def convert(raw_rows: list[dict], header: list[str], guide: dict) -> tuple[list[dict], list[str], list[str]]:
    """Returns (rows in import format, notes about interpretations, problems that need fixing)."""
    allowed = {c: g["allowed"] for c, g in guide.items()}
    colmap = {h: COLUMNS[_key(h)] for h in header if _key(h) in COLUMNS}
    notes, problems, out, detected = [], [], [], {}
    if "contains_pii" not in colmap.values():
        notes.append("Página1 has no 'Contains PII' column: every row is treated as a public record (contains_pii = no).")

    for n, raw in enumerate(raw_rows, start=2):
        r = {colmap[h]: (v or "").strip() for h, v in raw.items() if h in colmap}
        if not any(r.values()):
            continue
        rid = r.get("id", "")
        tag = rid or f"row {n}"
        o = {c: "" for c in OUT_COLUMNS}
        o["id"] = rid
        o["title"] = r.get("title", "")
        o["creator"] = " ".join(r.get("creator", "").split())
        o["description"] = r.get("description", "")
        o["notes"] = r.get("notes", "")
        o["entered_by"] = r.get("entered_by", "")

        # places: free text, separated by ';' only, so "Hopewell, Virginia, USA" stays one place.
        # Coordinates are looked up later (places.py) and remembered in the Places tab.
        places = []
        for p in r.get("node", "").split(";"):
            p = " ".join(p.split())
            if p and p.casefold() not in {x.casefold() for x in places}:
                places.append(p)
        if not places:
            problems.append(f"{tag}: no place in the Node column.")
        for i, p in enumerate(places[:3]):
            o[f"node_{i + 1}"] = p
        if len(places) > 3:
            problems.append(f"{tag}: more than 3 places in Node. Keep it to 3, separated by ';'.")

        # date
        raw_date = r.get("date", "")
        d = parse_date(raw_date)
        if d is None:
            problems.append(f"{tag}: could not read the date '{raw_date}'. Use e.g. 'July 24, 2009', 'July 2009' or '2009'.")
        o["date"] = d or ""
        if r.get("end_date"):
            e = parse_date(r["end_date"])
            if e is None:
                problems.append(f"{tag}: could not read the end date '{r['end_date']}'.")
            o["end_date"] = e or ""
        o["date_certainty"] = match(r.get("date_certainty", ""), allowed["date_certainty"], 0.8) or "as stated"

        # passages
        raw_p = r.get("passage", "")
        whole = match(raw_p, allowed["passage"], 0.9)
        parts = [whole] if whole else [p.strip() for p in re.split(r"[/;,]", raw_p) if p.strip()]
        found = []
        for p in parts:
            m = p if p in allowed["passage"] else match(p, allowed["passage"], 0.8)
            if m is None:
                problems.append(f"{tag}: passage '{p}' is not in the passage list.")
            elif m not in found:
                found.append(m)
                if m != p:
                    notes.append(f"{tag}: passage '{p}' read as '{m}'.")
        o["passage"] = found[0] if found else ""
        o["passage_2"] = found[1] if len(found) > 1 else ""

        # register
        reg = r.get("register", "")
        m = match(reg, allowed["register"], 0.75)
        if reg and m is None:
            problems.append(f"{tag}: register '{reg}' is not in the register list.")
        elif m and m != reg:
            notes.append(f"{tag}: register '{reg}' read as '{m}'.")
        o["register"] = m or ""

        # language, PII, rights, finding
        lang = r.get("language", "") or detect_language(o["title"])
        o["language"] = lang if lang in allowed["language"] else "other"
        if not r.get("language") and o["language"]:
            detected.setdefault(o["language"], []).append(rid)
        if "contains_pii" in colmap.values():
            o["contains_pii"] = match(r.get("contains_pii", ""), allowed["contains_pii"], 0.9) or "unsure"
        else:
            o["contains_pii"] = "no"
        o["rights"] = match(r.get("rights", ""), allowed["rights"], 0.8) or "unknown"
        o["chlordecone_finding"] = match(r.get("chlordecone_finding", ""), allowed["chlordecone_finding"], 0.8) or ""

        # link
        url = r.get("link_url", "")
        if not url and r.get("file_link", "").startswith("http"):
            url = r["file_link"]
        if url:
            real = unwrap_link(url)
            if real != url:
                notes.append(f"{tag}: Google redirect link replaced with {real}")
            if "drive.google.com" in real:
                o["file_type"], o["file_name"] = "pdf", f"{rid}.pdf"
                o["notes"] = (o["notes"] + " " if o["notes"] else "") + f"Source file: {real}"
            else:
                o["file_type"], o["link"] = "link", real
        else:
            problems.append(f"{tag}: no link. Paste the full address into the 'Link URL' column.")
            o["file_type"] = "link"
        out.append(o)
    if detected:
        notes.append("Language detected from titles: " + "; ".join(f"{k}: {len(v)} rows" for k, v in sorted(detected.items()))
                     + ". Add a 'Language' column to Página1 to set it yourself.")
    return out, notes, problems
