"""Offline local reconciliation for MINTORA monthly usage archives.

Provider statement CSV columns: month,provider,model,usage_unit,total_units.
No network access, API keys or customer prompts are required.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import shutil
import zipfile
from collections import defaultdict
from pathlib import Path


def read_usage_archive(path):
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        required = {"usage.csv", "manifest.json", "SHA256SUMS.json"}
        if not required.issubset(names):
            raise ValueError("Archive is missing required files")
        manifest_bytes = archive.read("manifest.json")
        manifest = json.loads(manifest_bytes)
        checksums = json.loads(archive.read("SHA256SUMS.json"))
        usage_bytes = archive.read("usage.csv")
    if hashlib.sha256(usage_bytes).hexdigest() != checksums.get("usage.csv"):
        raise ValueError("usage.csv checksum mismatch")
    if hashlib.sha256(manifest_bytes).hexdigest() != checksums.get("manifest.json"):
        raise ValueError("manifest checksum mismatch")
    if manifest.get("usage_source") != "provider_reported":
        raise ValueError("Archive does not contain provider-reported usage")
    rows = list(csv.DictReader(io.StringIO(usage_bytes.decode("utf-8"))))
    if len(rows) != int(manifest.get("record_count", -1)):
        raise ValueError("Archive record count does not match manifest")
    for row in rows:
        row["total_units"] = int(row["total_units"])
        row["tenant_id"] = str(row["tenant_id"])
        if row["usage_unit"] != "tokens":
            raise ValueError("Unsupported customer usage unit in archive")
    return manifest, rows


def read_provider_statement(path, expected_month):
    with open(path, encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    required = {"month", "provider", "model", "usage_unit", "total_units"}
    if not rows or not required.issubset(set(rows[0])):
        raise ValueError("Provider CSV needs month,provider,model,usage_unit,total_units columns")
    normalized = []
    for row in rows:
        if row["month"].strip() != expected_month:
            raise ValueError("Provider statement month does not match usage archive")
        units = row["usage_unit"].strip().lower()
        if units != "tokens":
            raise ValueError("Provider statement units must be normalized to tokens before comparison")
        total = int(row["total_units"])
        if total < 0:
            raise ValueError("Provider totals cannot be negative")
        normalized.append({
            "provider": row["provider"].strip().lower(),
            "model": row["model"].strip(),
            "usage_unit": units,
            "total_units": total,
        })
    return normalized


def reconcile(customer_rows, provider_rows, *, threshold_percent=2.0, threshold_units=1000):
    customer = defaultdict(lambda: defaultdict(int))
    customer_names = defaultdict(dict)
    for row in customer_rows:
        key = (row["provider"], row["model"], row["usage_unit"])
        tenant_id = row["tenant_id"]
        customer[key][tenant_id] += int(row["total_units"])
        if row.get("tenant_name"):
            customer_names[key][tenant_id] = row["tenant_name"]
    provider = defaultdict(int)
    for row in provider_rows:
        key = (row["provider"], row["model"], row["usage_unit"])
        provider[key] += int(row["total_units"])
    results = []
    for key in sorted(set(customer) | set(provider)):
        attributed = sum(customer[key].values())
        reported = provider.get(key)
        if reported is None:
            status, difference, percent = "INCOMPLETE", None, None
        else:
            difference = reported - attributed
            percent = abs(difference) / max(reported, 1) * 100
            status = "WARNING" if abs(difference) > threshold_units and percent > threshold_percent else "PASS"
        results.append({
            "provider": key[0], "model": key[1], "usage_unit": key[2],
            "customer_attributed_total": attributed,
            "provider_reported_total": reported,
            "unattributed_difference": difference,
            "difference_percent": round(percent, 4) if percent is not None else None,
            "status": status,
            "customer_breakdown": dict(sorted(customer[key].items())),
            "customer_names": dict(sorted(customer_names[key].items())),
        })
    if not results:
        return {"status": "INCOMPLETE", "groups": [], "summary": "No comparable usage data"}
    overall = "INCOMPLETE" if any(x["status"] == "INCOMPLETE" for x in results) else (
        "WARNING" if any(x["status"] == "WARNING" for x in results) else "PASS"
    )
    return {
        "status": overall,
        "groups": results,
        "summary": "Totals are compared only within matching provider/model/unit groups.",
    }


def write_reports(report, month, output_dir):
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    json_path = output / f"reconciliation-{month}.json"
    csv_path = output / f"reconciliation-{month}.csv"
    html_path = output / f"reconciliation-{month}.html"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    fields = ["provider","model","usage_unit","customer_attributed_total","provider_reported_total",
              "unattributed_difference","difference_percent","status","customer_breakdown","customer_names"]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in report["groups"]:
            writer.writerow({**row,
                "customer_breakdown": json.dumps(row["customer_breakdown"], ensure_ascii=False),
                "customer_names": json.dumps(row["customer_names"], ensure_ascii=False)})
    body_rows = []
    for row in report["groups"]:
        body_rows.append("<tr>" + "".join(
            f"<td>{html.escape(str(row.get(key, 'MISSING')))}</td>"
            for key in ("provider","model","usage_unit","customer_attributed_total",
                        "provider_reported_total","unattributed_difference","difference_percent","status")
        ) + "</tr>")
    html_doc = (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        f"<title>MINTORA Reconciliation {html.escape(month)}</title>"
        "<h1>MINTORA Monthly Usage Reconciliation</h1>"
        f"<p>Month: {html.escape(month)} | Overall: {html.escape(report['status'])}</p>"
        "<table border='1'><thead><tr><th>Provider</th><th>Model</th><th>Unit</th>"
        "<th>Customer total</th><th>Provider total</th><th>Difference</th>"
        "<th>Difference %</th><th>Status</th></tr></thead><tbody>"
        + "".join(body_rows) + "</tbody></table></html>"
    )
    html_path.write_text(html_doc, encoding="utf-8")
    return {"json": str(json_path), "csv": str(csv_path), "html": str(html_path)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True)
    parser.add_argument("--provider-report", required=True)
    parser.add_argument("--config", default=None)
    parser.add_argument("--output", default=None)
    parser.add_argument("--threshold-percent", type=float, default=None)
    parser.add_argument("--threshold-units", type=int, default=None)
    args = parser.parse_args(argv)
    config_path = Path(args.config) if args.config else Path(__file__).with_name("config.json")
    if not config_path.is_file():
        config_path = Path(__file__).with_name("config.example.json")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    rules = config.get("reconciliation", {})
    reports = config.get("reports", {})
    base = config_path.resolve().parent
    output = Path(args.output or reports.get("directory", "./reports"))
    if not output.is_absolute():
        output = base / output
    threshold_percent = args.threshold_percent if args.threshold_percent is not None else float(rules.get("alert_percentage_difference", 2.0))
    threshold_units = args.threshold_units if args.threshold_units is not None else int(rules.get("alert_absolute_difference", 1000))
    import_rules = config.get("import", {})
    archive_path = Path(args.archive)
    if not archive_path.is_absolute() and not archive_path.is_file():
        archive_dir = Path(import_rules.get("monthly_archive_directory", "./incoming"))
        if not archive_dir.is_absolute():
            archive_dir = base / archive_dir
        archive_path = archive_dir / archive_path.name
    archive_path = archive_path.resolve()
    provider_path = Path(args.provider_report)
    if not provider_path.is_absolute() and not provider_path.is_file():
        provider_path = archive_path.parent / provider_path.name
    provider_path = provider_path.resolve()
    manifest, customer = read_usage_archive(archive_path)
    provider = read_provider_statement(provider_path, manifest["month"])
    archive_hash = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    storage_rules = config.get("storage", {})
    verified_default = str(Path(storage_rules.get("directory", "./data")) / "verified")
    verified_dir = Path(import_rules.get("move_verified_archives_to", verified_default))
    if not verified_dir.is_absolute():
        verified_dir = base / verified_dir
    if verified_dir.is_symlink():
        raise ValueError("Verified archive destination must not be a symlink")
    verified_dir.mkdir(parents=True, exist_ok=True)
    verified_copy = verified_dir / archive_path.name
    if verified_copy.exists() and hashlib.sha256(verified_copy.read_bytes()).hexdigest() != archive_hash:
        verified_copy = verified_dir / f"{archive_path.stem}-{archive_hash[:12]}{archive_path.suffix}"
    if not verified_copy.exists():
        shutil.copyfile(archive_path, verified_copy)
    report = reconcile(customer, provider, threshold_percent=threshold_percent,
                       threshold_units=threshold_units)
    report["month"] = manifest["month"]
    report["source_archive_sha256"] = archive_hash
    report["verified_archive_copy"] = str(verified_copy)
    paths = write_reports(report, manifest["month"], output)
    print(json.dumps({"status": report["status"], "reports": paths}, ensure_ascii=False))
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
