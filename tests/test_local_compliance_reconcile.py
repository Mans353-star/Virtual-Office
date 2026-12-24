import csv
import io
import json
import zipfile

import pytest

from local_compliance_center.reconcile import read_usage_archive, read_provider_statement, reconcile, write_reports


def _archive(path, rows):
    import hashlib
    usage = io.StringIO(newline="")
    fields = ["tenant_id","provider","model","usage_unit","input_units","output_units",
              "cached_units","total_units","call_count"]
    writer = csv.DictWriter(usage, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    data = usage.getvalue().encode()
    manifest = {"schema_version":1,"month":"2026-12","record_count":len(rows),
                "usage_source":"provider_reported"}
    mb = (json.dumps(manifest, indent=2) + "\n").encode()
    sums = {"usage.csv":hashlib.sha256(data).hexdigest(),
            "manifest.json":hashlib.sha256(mb).hexdigest()}
    with zipfile.ZipFile(path,"w") as zf:
        zf.writestr("usage.csv",data)
        zf.writestr("manifest.json",mb)
        zf.writestr("SHA256SUMS.json",json.dumps(sums))
    return path


def test_reconciliation_detects_unattributed_platform_usage(tmp_path):
    archive = _archive(tmp_path/"usage.zip", [
        {"tenant_id":"a","provider":"openai","model":"m1","usage_unit":"tokens",
         "input_units":60,"output_units":40,"cached_units":0,"total_units":100,"call_count":1},
        {"tenant_id":"b","provider":"openai","model":"m1","usage_unit":"tokens",
         "input_units":30,"output_units":10,"cached_units":0,"total_units":40,"call_count":1},
    ])
    _, customer = read_usage_archive(archive)
    provider = [{"provider":"openai","model":"m1","usage_unit":"tokens","total_units":200}]
    report = reconcile(customer, provider, threshold_units=10, threshold_percent=2)
    assert report["status"] == "WARNING"
    assert report["groups"][0]["customer_attributed_total"] == 140
    assert report["groups"][0]["unattributed_difference"] == 60
    assert report["groups"][0]["customer_breakdown"] == {"a":100,"b":40}


def test_missing_provider_group_is_incomplete_not_zero(tmp_path):
    archive = _archive(tmp_path/"usage.zip", [
        {"tenant_id":"a","provider":"gemini","model":"m1","usage_unit":"tokens",
         "input_units":1,"output_units":1,"cached_units":0,"total_units":2,"call_count":1},
    ])
    _, customer = read_usage_archive(archive)
    report = reconcile(customer, [])
    assert report["status"] == "INCOMPLETE"
    assert report["groups"][0]["provider_reported_total"] is None


def test_provider_statement_requires_matching_month_and_units(tmp_path):
    path = tmp_path/"provider.csv"
    path.write_text("month,provider,model,usage_unit,total_units\n2026-11,openai,m1,tokens,20\n")
    with pytest.raises(ValueError, match="month"):
        read_provider_statement(path, "2026-12")
    path.write_text("month,provider,model,usage_unit,total_units\n2026-12,openai,m1,requests,20\n")
    with pytest.raises(ValueError, match="units"):
        read_provider_statement(path, "2026-12")


def test_report_files_are_written(tmp_path):
    report = reconcile([], [{"provider":"openai","model":"m1","usage_unit":"tokens","total_units":5}])
    paths = write_reports(report, "2026-12", tmp_path)
    assert all(__import__("pathlib").Path(path).is_file() for path in paths.values())

def test_cli_archives_verified_source_and_uses_editable_config(tmp_path):
    from local_compliance_center.reconcile import main

    archive = _archive(tmp_path/"mintora-usage-2026-12.zip", [
        {"tenant_id":"a","provider":"openai","model":"m1","usage_unit":"tokens",
         "input_units":10,"output_units":5,"cached_units":0,"total_units":15,"call_count":1},
    ])
    provider = tmp_path/"provider.csv"
    provider.write_text("month,provider,model,usage_unit,total_units\\n2026-12,openai,m1,tokens,15\\n", encoding="utf-8")
    config = tmp_path/"config.json"
    config.write_text(json.dumps({
        "reconciliation":{"alert_absolute_difference":1000,"alert_percentage_difference":2},
        "import":{"move_verified_archives_to":"./data/verified"},
        "reports":{"directory":"./reports"},
    }), encoding="utf-8")
    result = main(["--archive",str(archive),"--provider-report",str(provider),"--config",str(config)])
    assert result == 0
    assert (tmp_path/"data/verified"/archive.name).is_file()
    assert (tmp_path/"reports/reconciliation-2026-12.json").is_file()
