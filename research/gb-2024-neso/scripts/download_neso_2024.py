#!/usr/bin/env python3
"""Download and audit official NESO 2024 source files.

The raw sources are publicly available under the NESO Open Data Licence.
No private research files or credentials are used. The output is uploaded
as a short-lived GitHub Actions artifact and is not committed to Git.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import time
import urllib.request
from datetime import datetime
from pathlib import Path

OUT = Path("data/raw/gb_2024")
OUT.mkdir(parents=True, exist_ok=True)
MANIFEST_PATH = Path("data/acquisition_manifest_gb_2024.json")

SOURCES = {
    "wind_operational_metered_2024_2025": (
        "https://api.neso.energy/dataset/7f7fa642-6eff-4b8f-9e8b-7ede1ba50e20/"
        "resource/3ac8c742-d601-4b6c-9779-e69cea94e134/download/"
        "monthly-operational-metered-wind-output-2024-2025.csv"
    ),
    "historic_demand_2024": (
        "https://api.neso.energy/dataset/8f2fe0af-871c-488d-8bad-960426f24601/"
        "resource/f6d02c0f-957b-48cb-82ee-09003f2ba759/download/demanddata_2024.csv"
    ),
    "day_ahead_constraints_scotex": (
        "https://api.neso.energy/dataset/cf3cbc92-2d5d-4c2b-bd29-e11a21070b26/"
        "resource/38a18ec1-9e40-465d-93fb-301e80fd1352/download/"
        "day-ahead-constraints-limits-and-flow-output-v1.5.csv"
    ),
}

def write_manifest(manifest: dict) -> None:
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

def parse_date(value: str):
    value = str(value).strip()
    for fmt in ("%d-%b-%Y", "%d-%b-%y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    return None

def inspect_csv(path: Path) -> dict:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header:
            raise RuntimeError(f"CSV has no header: {path.name}")
        rows = 0
        first_row = None
        last_row = None
        for row in reader:
            rows += 1
            if first_row is None:
                first_row = row
            last_row = row
    return {
        "rows": rows,
        "columns": [str(x).strip() for x in header],
        "first_data_row": first_row,
        "last_data_row": last_row,
    }

def download(name: str, url: str) -> dict:
    path = OUT / f"{name}.csv"
    part = path.with_suffix(".csv.part")
    last_error = None

    for attempt in range(1, 4):
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "GB-2024-NESO-Research-Data-Acquisition/1.0",
                    "Accept": "text/csv,application/octet-stream,*/*",
                },
            )
            digest = hashlib.sha256()
            byte_count = 0
            with urllib.request.urlopen(request, timeout=300) as response:
                status = getattr(response, "status", 200)
                content_type = response.headers.get("Content-Type", "")
                with part.open("wb") as f:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        digest.update(chunk)
                        byte_count += len(chunk)

            if status != 200:
                raise RuntimeError(f"HTTP status {status}")
            if byte_count < 1000:
                raise RuntimeError(f"Unexpectedly small response: {byte_count} bytes")
            with part.open("rb") as f:
                prefix = f.read(2048).lstrip().lower()
            if prefix.startswith(b"<!doctype html") or prefix.startswith(b"<html"):
                raise RuntimeError("Received an HTML page instead of a CSV file")

            os.replace(part, path)
            audit = inspect_csv(path)
            record = {
                "name": name,
                "url": url,
                "http_status": status,
                "content_type": content_type,
                "bytes": byte_count,
                "sha256": digest.hexdigest(),
                **audit,
                "local_file": str(path),
            }
            print("SOURCE_OK " + json.dumps(record, ensure_ascii=False), flush=True)
            return record
        except Exception as exc:
            last_error = repr(exc)
            print(
                "SOURCE_RETRY "
                + json.dumps({"name": name, "attempt": attempt, "error": last_error}),
                flush=True,
            )
            try:
                part.unlink(missing_ok=True)
            except Exception:
                pass
            if attempt < 3:
                time.sleep(2 ** attempt)

    raise RuntimeError(f"Failed to download {name}: {last_error}")

def validate_demand(record: dict) -> dict:
    path = Path(record["local_file"])
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            raise RuntimeError("2024 demand CSV has no field names")
        cols = {str(c).strip().upper(): c for c in reader.fieldnames}
        date_col = cols.get("SETTLEMENT_DATE")
        period_col = cols.get("SETTLEMENT_PERIOD")
        if not date_col or not period_col:
            raise RuntimeError(f"Missing settlement date/period fields: {reader.fieldnames}")

        period_counts = {}
        seen = set()
        duplicates = 0
        rows_2024 = 0
        for row in reader:
            d = parse_date(row.get(date_col, ""))
            if d is None or d.year != 2024:
                continue
            try:
                sp = int(float(row[period_col]))
            except Exception:
                continue
            rows_2024 += 1
            period_counts[d.isoformat()] = period_counts.get(d.isoformat(), 0) + 1
            key = (d.isoformat(), sp)
            if key in seen:
                duplicates += 1
            seen.add(key)

    result = {
        "rows_2024": rows_2024,
        "unique_date_period_keys": len(seen),
        "duplicate_date_period_keys": duplicates,
        "periods_2024_03_31": period_counts.get("2024-03-31"),
        "periods_2024_10_27": period_counts.get("2024-10-27"),
        "date_min": min(period_counts) if period_counts else None,
        "date_max": max(period_counts) if period_counts else None,
    }
    if rows_2024 != 17568 or duplicates != 0 or len(seen) != 17568:
        raise RuntimeError("2024 demand coverage/uniqueness check failed: " + json.dumps(result))
    if result["periods_2024_03_31"] != 46 or result["periods_2024_10_27"] != 50:
        raise RuntimeError("2024 daylight-saving settlement-period check failed: " + json.dumps(result))
    print("DEMAND_VALIDATION " + json.dumps(result), flush=True)
    return result

def main() -> None:
    manifest = {
        "project": "GB electricity risk-sharing research",
        "purpose": "Independent 2024 operational-outturn validation data acquisition",
        "licence": "NESO Open Data Licence",
        "retrieved_utc": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "method_notes": {
            "wind": "Operational metered regional wind output; it is not a day-ahead forecast error.",
            "demand": "Half-hourly 2024 historic demand and Scottish Transfer Volume.",
            "scotex": "Day-ahead constraint flows and limits; the published definition changes from 2024-04-22, so the analysis must treat pre/post-break observations separately and use the post-break period for like-for-like estimates.",
        },
        "sources": {},
    }
    write_manifest(manifest)

    for name, url in SOURCES.items():
        record = download(name, url)
        manifest["sources"][name] = record
        write_manifest(manifest)

    manifest["demand_validation"] = validate_demand(
        manifest["sources"]["historic_demand_2024"]
    )
    manifest["status"] = "all_sources_downloaded_and_demand_validated"
    write_manifest(manifest)
    print("ACQUISITION_COMPLETE " + json.dumps({
        "files": len(manifest["sources"]),
        "bytes_total": sum(x["bytes"] for x in manifest["sources"].values()),
        "demand_validation": manifest["demand_validation"],
    }), flush=True)

if __name__ == "__main__":
    main()
