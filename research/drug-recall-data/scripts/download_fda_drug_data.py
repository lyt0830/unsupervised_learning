#!/usr/bin/env python3
"""Download and audit official openFDA bulk ZIP snapshots.

Only public FDA-hosted files are used. Raw ZIPs are preserved byte-for-byte.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import sys
import urllib.request
import zipfile

BASE = "https://download.open.fda.gov/"
SOURCES = {
    "drug_enforcement": "drug/enforcement/drug-enforcement-0001-of-0001.json.zip",
    "drug_ndc": "drug/ndc/drug-ndc-0001-of-0001.json.zip",
    "drug_orangebook": "drug/orangebook/drug-orangebook-0001-of-0001.json.zip",
}
OUT = pathlib.Path("data/raw")
OUT.mkdir(parents=True, exist_ok=True)
manifest = {
    "project": "FDA drug recall and pharmaceutical market supply reallocation",
    "retrieved_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
    "source_index": "https://open.fda.gov/data/downloads/",
    "policy": "Official public FDA/openFDA sources only; no paid services.",
    "datasets": {},
}

def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def inspect_json_from_zip(path: pathlib.Path):
    with zipfile.ZipFile(path) as zf:
        bad = zf.testzip()
        if bad:
            raise RuntimeError(f"ZIP CRC failure in member: {bad}")
        json_members = [n for n in zf.namelist() if n.lower().endswith(".json")]
        if not json_members:
            raise RuntimeError("No JSON member found in ZIP")
        summaries = []
        for name in json_members:
            with zf.open(name) as raw:
                obj = json.load(raw)
            if isinstance(obj, dict):
                results = obj.get("results")
                if isinstance(results, list):
                    n_records = len(results)
                    fields = sorted({k for row in results[:100] if isinstance(row, dict) for k in row})
                    meta_total = (obj.get("meta") or {}).get("results", {}).get("total")
                else:
                    n_records, fields, meta_total = None, sorted(obj.keys()), None
            elif isinstance(obj, list):
                n_records = len(obj)
                fields = sorted({k for row in obj[:100] if isinstance(row, dict) for k in row})
                meta_total = None
            else:
                n_records, fields, meta_total = None, [], None
            summaries.append({
                "member": name,
                "records_in_file": n_records,
                "meta_total": meta_total,
                "sample_fields": fields,
            })
    return summaries

all_ok = True
for key, relative in SOURCES.items():
    url = BASE + relative
    target = OUT / pathlib.Path(relative).name
    entry = {"url": url, "status": "started"}
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "research-data-acquisition/1.0 (academic reproducibility)"}
        )
        with urllib.request.urlopen(req, timeout=120) as response, target.open("wb") as dest:
            entry["http_status"] = getattr(response, "status", None)
            entry["content_type"] = response.headers.get("Content-Type")
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                dest.write(block)
        entry["file_name"] = target.name
        entry["bytes"] = target.stat().st_size
        entry["sha256"] = sha256_file(target)
        if not zipfile.is_zipfile(target):
            raise RuntimeError("Downloaded response is not a valid ZIP archive")
        entry["zip_integrity"] = "passed" if zipfile.ZipFile(target).testzip() is None else "failed"
        if entry["zip_integrity"] != "passed":
            raise RuntimeError("ZIP CRC integrity test failed")
        entry["json_members"] = inspect_json_from_zip(target)
        entry["status"] = "downloaded_and_validated"
    except Exception as exc:
        all_ok = False
        entry["status"] = "failed"
        entry["error"] = f"{type(exc).__name__}: {exc}"
        if target.exists() and target.stat().st_size == 0:
            target.unlink()
    manifest["datasets"][key] = entry
    print(json.dumps({key: entry}, ensure_ascii=False))

manifest_path = pathlib.Path("data/acquisition_manifest.json")
manifest_path.parent.mkdir(parents=True, exist_ok=True)
manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("\nMANIFEST=" + str(manifest_path))
print("SUCCESSFUL_DATASETS=" + str(sum(v["status"] == "downloaded_and_validated" for v in manifest["datasets"].values())))
if not all_ok:
    sys.exit(1)

# Workflow trigger commit: execute the validated acquisition pipeline.
