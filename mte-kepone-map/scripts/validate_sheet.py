#!/usr/bin/env python3
"""
validate_sheet.py - check an exported source-records CSV before it is imported into the graph.

Uses mte_column_guide.csv (same folder) as the single source of truth for allowed values,
so adding a new place or source type there is enough for this script.

Usage
  python validate_sheet.py data.csv
  python validate_sheet.py data.csv --guide path/to/mte_column_guide.csv

Prints every problem with its spreadsheet row and column. Exits with code 1 if there are
errors (warnings alone don't fail), so the import script can refuse bad data.
Standard library only; no installs needed.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ID_RE = re.compile(r"^MTE-[A-Z]{2}-\d{3}$")
DATE_RE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$")
# Signs that Sheets/Excel converted a date: 4/19/1976, 19/04/1976, 1976-04-19 00:00:00, 31260
CONVERTED_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}$|^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}|^\d{5}$")
LIMITS = {"title": 300, "creator": 200, "description": 2000}


def load_guide(path: Path) -> dict[str, dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        guide = {}
        for row in csv.DictReader(f):
            allowed = [v.strip() for v in row["allowed_values"].split("|") if v.strip()]
            guide[row["column"]] = {**row, "allowed": allowed}
    return guide


def check_date(value: str) -> str | None:
    if CONVERTED_RE.match(value):
        return (f"'{value}' looks like the spreadsheet converted it. Format the column as "
                "plain text and write YYYY, YYYY-MM or YYYY-MM-DD.")
    m = DATE_RE.match(value)
    if not m:
        return f"'{value}' is not a valid date. Use YYYY, YYYY-MM or YYYY-MM-DD (e.g. 1976, 1976-04, 1976-04-19)."
    _, month, day = m.groups()
    if month and not 1 <= int(month) <= 12:
        return f"'{value}': month must be 01-12."
    if day and not 1 <= int(day) <= 31:
        return f"'{value}': day must be 01-31."
    return None


def validate(rows: list[dict], header: list[str], guide: dict) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    missing = [c for c in guide if c not in header]
    extra = [c for c in header if c not in guide]
    if missing:
        errors.append(f"Missing columns: {', '.join(missing)}. Don't rename or delete columns.")
    if extra:
        errors.append(f"Unknown columns: {', '.join(extra)}. Add new columns to the guide first.")
    if missing:
        return errors, warnings

    seen_ids: dict[str, int] = {}
    for i, raw in enumerate(rows, start=2):  # row 1 is the header in the sheet
        row = {k: (v or "").strip() for k, v in raw.items() if k}
        if not any(row.values()):
            continue

        def err(col: str, msg: str) -> None:
            where = row.get("id") or f"Row {i}"
            errors.append(f"{where}, {col}: {msg}")

        # required fields
        for col, spec in guide.items():
            if spec["required"] == "yes" and not row.get(col):
                err(col, f"required. {spec['rule']}")

        # id
        rid = row.get("id", "")
        if rid:
            if not ID_RE.match(rid):
                err("id", guide["id"]["error_message"])
            key = rid.upper()
            if key in seen_ids:
                err("id", f"duplicate of row {seen_ids[key]}.")
            seen_ids.setdefault(key, i)

        # choices
        for col, spec in guide.items():
            v = row.get(col, "")
            if spec["type"] == "choice" and v and v not in spec["allowed"]:
                hint = ""
                if col.startswith("node") and ";" in v:
                    hint = " For two places, put the second in node_2."
                err(col, f"'{v}' is not allowed. Choose one of: {', '.join(spec['allowed'])}.{hint}")

        # lengths
        for col, limit in LIMITS.items():
            if len(row.get(col, "")) > limit:
                err(col, f"too long ({len(row[col])} characters, max {limit}).")

        # dates
        for col in ("date", "end_date"):
            v = row.get(col, "")
            if v:
                problem = check_date(v)
                if problem:
                    err(col, problem)
        if row.get("date") and row.get("end_date") and row["end_date"] < row["date"]:
            err("end_date", f"{row['end_date']} is before date {row['date']}.")

        # nodes and passages: no repeats
        nodes = [row.get(c, "") for c in ("node_1", "node_2", "node_3") if row.get(c)]
        if len(nodes) != len(set(nodes)):
            err("node_2", "the same place appears twice.")
        if row.get("node_3") and not row.get("node_2"):
            err("node_2", "fill node_2 before node_3.")
        if row.get("passage") and row.get("passage") == row.get("passage_2"):
            err("passage_2", "same as passage; leave blank instead.")

        # files, links, rights
        ft = row.get("file_type", "")
        link = row.get("link", "")
        if "link" in ft and not link:
            err("link", "required because file_type includes link.")
        if link:
            if not link.startswith(("http://", "https://")) or " " in link:
                err("link", guide["link"]["error_message"])
            elif "google.com/url" in link:
                err("link", "this is a Google redirect link. Open it and copy the real address instead.")
        fname = row.get("file_name", "")
        if "pdf" in ft and not fname:
            err("file_name", "required because file_type includes pdf.")
        if fname and rid and fname != f"{rid}.pdf":
            err("file_name", f"should be {rid}.pdf to match the id.")
        if "pdf" in ft and row.get("rights") in ("link only", "unknown"):
            err("rights", "a PDF can only be hosted if rights are 'public domain' or 'permission granted'. "
                          "Use file_type 'link' instead, or confirm the rights.")

        # privacy
        pii = row.get("contains_pii", "")
        if pii in ("yes", "unsure"):
            warnings.append(f"Row {i} ({rid}): contains_pii is '{pii}'. This document must go through "
                            "the local scrubber and PII review; it can't use the public-record path.")
            if row.get("language") and row.get("language") != "en":
                err("language", "documents with personal information can only be scrubbed in English for now.")

    return errors, warnings


def main() -> None:
    p = argparse.ArgumentParser(description="Validate an exported source-records CSV")
    p.add_argument("csv_file", type=Path)
    p.add_argument("--guide", type=Path, default=HERE / "mte_column_guide.csv")
    args = p.parse_args()

    if not args.guide.exists():
        sys.exit(f"Column guide not found: {args.guide}")
    guide = load_guide(args.guide)
    with args.csv_file.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        header = [h.strip() for h in (reader.fieldnames or [])]
        reader.fieldnames = header
        rows = list(reader)

    errors, warnings = validate(rows, header, guide)
    filled = sum(1 for r in rows if any((v or "").strip() for v in r.values() if v is not None))

    for w in warnings:
        print(f"WARNING  {w}")
    for e in errors:
        print(f"ERROR    {e}")
    print(f"\n{filled} records checked: {len(errors)} errors, {len(warnings)} warnings.")
    if errors:
        print("Fix the errors in the spreadsheet, export again, and re-run.")
        sys.exit(1)
    print("Ready to import.")


if __name__ == "__main__":
    main()
