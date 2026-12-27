import subprocess

import pytest

from upload_scanner import scan_uploaded_file


def test_clean_file_is_accepted_when_scanner_reports_clean(tmp_path):
    path = tmp_path / "safe.pdf"
    path.write_bytes(b"%PDF-1.7")
    calls = []
    result = scan_uploaded_file(
        path, environ={"MINTORA_UPLOAD_SCAN_MODE": "required"},
        which=lambda _name: "/usr/bin/clamscan",
        runner=lambda args, **kwargs: calls.append((args, kwargs)) or type("R", (), {"returncode": 0})(),
    )
    assert result == {"clean": True, "status": "clean", "error": None}
    assert calls[0][0][0:3] == ["/usr/bin/clamscan", "--no-summary", "--infected"]
    assert calls[0][1]["timeout"] == 30


def test_infected_file_is_rejected():
    result = scan_uploaded_file(
        "/tmp/suspicious.bin",
        environ={"MINTORA_UPLOAD_SCAN_MODE": "required"},
        which=lambda _name: "/usr/bin/clamscan",
        runner=lambda *_args, **_kwargs: type("R", (), {"returncode": 1})(),
    )
    assert result["clean"] is False
    assert result["status"] == "infected"


def test_production_requires_scanner_when_binary_is_missing():
    result = scan_uploaded_file(
        "/tmp/file.pdf",
        environ={"MINTORA_ENV": "production"},
        which=lambda _name: None,
    )
    assert result["clean"] is False
    assert result["status"] == "scanner_unavailable"


def test_development_optional_mode_marks_file_unscanned_when_binary_missing():
    result = scan_uploaded_file("/tmp/file.pdf", environ={}, which=lambda _name: None)
    assert result == {"clean": True, "status": "not_scanned", "error": None}


def test_scanner_timeout_fails_closed():
    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("clamscan", 30)

    result = scan_uploaded_file(
        "/tmp/file.pdf", environ={"MINTORA_UPLOAD_SCAN_MODE": "required"},
        which=lambda _name: "/usr/bin/clamscan", runner=timeout,
    )
    assert result["clean"] is False
    assert result["status"] == "scanner_error"


def test_explicit_off_mode_is_visible_in_scan_status():
    result = scan_uploaded_file("/tmp/file.pdf", environ={"MINTORA_UPLOAD_SCAN_MODE": "off"})
    assert result == {"clean": True, "status": "disabled", "error": None}



@pytest.mark.parametrize("mode", ["off", "optional"])
def test_production_refuses_disabled_or_optional_malware_scanning(mode):
    result = scan_uploaded_file(
        "/tmp/file.pdf",
        environ={"MINTORA_ENV": "production", "MINTORA_UPLOAD_SCAN_MODE": mode},
        which=lambda _name: None,
    )
    assert result["clean"] is False
    assert result["status"] == "configuration_error"
