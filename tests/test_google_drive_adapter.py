import json

import pytest
from urllib.parse import urlsplit

import google_drive_adapter as drive


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None, chunks=None):
        self.status = status
        self.body = body
        self.headers = headers or {}
        self.chunks = list(chunks) if chunks is not None else [body, b""]
    def read(self, _size=-1):
        return self.chunks.pop(0) if self.chunks else b""
    def getheader(self, name, default=None):
        return self.headers.get(name, default)


class FakeConnection:
    def __init__(self, response, calls):
        self.response = response
        self.calls = calls
    def request(self, method, target, headers):
        self.calls.append((method, target, headers))
    def getresponse(self):
        return self.response
    def close(self):
        self.calls.append(("closed",))


def _metadata(file_id="file-123", mime="video/mp4", size="10"):
    return FakeResponse(
        body=json.dumps({
            "id": file_id, "name": "sample.mp4", "mimeType": mime, "size": size,
        }).encode(),
    )


def _adapter(monkeypatch, tmp_path, responses):
    calls = []
    monkeypatch.setattr(
        drive, "validate_signed_url",
        lambda url, _hosts: {
            "host": "www.googleapis.com", "addresses": ["142.250.72.196"],
            "target": urlsplit(url).path + (("?" + urlsplit(url).query) if urlsplit(url).query else ""),
        },
    )
    queue = list(responses)
    monkeypatch.setattr(
        drive, "_PinnedHTTPSConnection",
        lambda *_args: FakeConnection(queue.pop(0), calls),
    )
    return drive.GoogleDriveAdapter(
        access_token="x" * 24, temp_root=tmp_path, max_bytes=100,
    ), calls


def test_google_drive_metadata_and_download_are_file_id_scoped(tmp_path, monkeypatch):
    adapter, calls = _adapter(
        monkeypatch, tmp_path,
        [_metadata(), FakeResponse(
            headers={"Content-Type": "video/mp4", "Content-Length": "10"},
            chunks=[b"video-data", b""],
        )],
    )
    result = adapter.download_file("file-123")
    assert result["id"] == "file-123"
    assert result["size"] == 10
    assert open(result["path"], "rb").read() == b"video-data"
    assert calls[0][0] == "GET"
    assert calls[0][2]["Authorization"] == "Bearer " + "x" * 24
    assert "file-123" in calls[0][1]


def test_google_drive_rejects_bad_ids_tokens_native_docs_and_large_metadata(tmp_path):
    with pytest.raises(ValueError):
        drive.GoogleDriveAdapter(access_token="short", temp_root=tmp_path)
    adapter = drive.GoogleDriveAdapter(access_token="x" * 24, temp_root=tmp_path)
    with pytest.raises(ValueError, match="file ID"):
        adapter.get_metadata("../secret")
    class Conn:
        def request(self, *_args, **_kwargs):
            pass
        def getresponse(self):
            return _metadata(mime="application/vnd.google-apps.document")
        def close(self):
            pass
    adapter._request = lambda _target: (Conn(), Conn().getresponse())
    with pytest.raises(ValueError, match="export format"):
        adapter.get_metadata("file-123")


def test_google_drive_rejects_disallowed_mime_and_oversized_download(tmp_path, monkeypatch):
    adapter, _calls = _adapter(
        monkeypatch, tmp_path,
        [_metadata(), FakeResponse(headers={
            "Content-Type": "application/x-executable", "Content-Length": "10",
        })],
    )
    with pytest.raises(ValueError, match="MIME"):
        adapter.download_file("file-123")
    adapter, _calls = _adapter(
        monkeypatch, tmp_path,
        [_metadata(size="999")],
    )
    with pytest.raises(ValueError, match="size limit"):
        adapter.get_metadata("file-123")


def test_google_drive_signed_redirect_uses_allowlisted_download(tmp_path, monkeypatch):
    adapter, _calls = _adapter(
        monkeypatch, tmp_path,
        [_metadata(), FakeResponse(status=302, headers={
            "Location": "https://abc.googleusercontent.com/download?token=temporary",
        })],
    )
    monkeypatch.setattr(
        drive, "download_signed_url",
        lambda *args, **kwargs: {
            "path": str(tmp_path / "redirect.mp4"), "size": 10,
            "content_type": "video/mp4", "host": "abc.googleusercontent.com",
        },
    )
    result = adapter.download_file("file-123")
    assert result["host"] == "abc.googleusercontent.com"


def test_google_drive_worker_resolver_requires_validated_read_grant(tmp_path, monkeypatch):
    calls = {}
    class Adapter:
        def __init__(self, **kwargs):
            calls["token"] = kwargs["access_token"]
        def download_file(self, file_id):
            calls["file_id"] = file_id
            return {"path": str(tmp_path / "download.bin")}
    monkeypatch.setattr(drive, "GoogleDriveAdapter", Adapter)
    resolver = drive.build_google_drive_resolver(
        token_provider=lambda **kwargs: "oauth-access-token",
        grant_validator=lambda **kwargs: kwargs["permission"] == "read" and bool(kwargs["grant_id"]),
        temp_root=tmp_path,
    )
    job = {"tenant_id": "a" * 32, "task_id": "task-1", "office_id": "editing_design"}
    ref = {
        "provider": "google_drive", "object_id": "file-123",
        "grant_id": "grant-1", "agent_id": "editor",
    }
    assert resolver(ref, tmp_path, job) == tmp_path / "download.bin"
    assert calls["file_id"] == "file-123"
    with pytest.raises(PermissionError):
        resolver({**ref, "grant_id": None}, tmp_path, job)


def test_google_drive_upload_uses_authenticated_multipart_and_validates_response(tmp_path, monkeypatch):
    source = tmp_path / "result.md"
    source.write_text("# Approved result", encoding="utf-8")
    calls = []
    monkeypatch.setattr(
        drive, "validate_signed_url",
        lambda url, _hosts: {
            "host": "www.googleapis.com", "addresses": ["142.250.72.196"],
            "target": urlsplit(url).path + (("?" + urlsplit(url).query) if urlsplit(url).query else ""),
        },
    )
    class UploadConnection:
        def __init__(self, *_args):
            pass
        def request(self, method, target, body=None, headers=None):
            calls.append((method, target, body, headers))
        def getresponse(self):
            return FakeResponse(status=201, body=b'{"id":"drive-file-1","name":"result.md"}')
        def close(self):
            pass
    monkeypatch.setattr(drive, "_PinnedHTTPSConnection", UploadConnection)
    adapter = drive.GoogleDriveAdapter(
        access_token="x" * 24, temp_root=tmp_path, max_bytes=1024,
    )

    result = adapter.upload_file(
        source, filename="result.md", mime_type="text/markdown",
    )

    assert result["id"] == "drive-file-1"
    method, target, body, headers = calls[0]
    assert method == "POST"
    assert "uploadType=multipart" in target
    assert headers["Authorization"] == "Bearer " + "x" * 24
    assert b"# Approved result" in body
    assert b"result.md" in body


def test_google_drive_upload_rejects_invalid_mime_and_oversized_files(tmp_path):
    source = tmp_path / "result.md"
    source.write_text("too large", encoding="utf-8")
    adapter = drive.GoogleDriveAdapter(
        access_token="x" * 24, temp_root=tmp_path, max_bytes=2,
    )
    with pytest.raises(ValueError, match="size limit"):
        adapter.upload_file(source, filename="result.md", mime_type="text/markdown")
    adapter = drive.GoogleDriveAdapter(
        access_token="x" * 24, temp_root=tmp_path, max_bytes=1024,
    )
    with pytest.raises(ValueError, match="MIME"):
        adapter.upload_file(source, filename="result.md", mime_type="invalid")
