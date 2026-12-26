import io
import zipfile

from werkzeug.datastructures import FileStorage

import app as mintora_app
import mintora_security

from mintora_security import (
    DOCX_MAX_ARCHIVE_ENTRIES,
    DOCX_MAX_MEMBER_BYTES,
    upload_content_problem,
)


def _docx(extra_entries=(), *, compression=zipfile.ZIP_DEFLATED):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=compression) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
        for name, payload in extra_entries:
            archive.writestr(name, payload)
    stream.seek(0)
    return FileStorage(stream=stream, filename="document.docx")


def test_valid_minimal_docx_is_accepted_and_stream_position_is_restored():
    upload = _docx()
    assert upload_content_problem(upload, "docx") is None
    assert upload.stream.tell() == 0


def test_docx_rejects_path_traversal_and_windows_separator_members():
    traversal = _docx([("../outside.txt", b"x")])
    assert "مسار داخلي غير آمن" in upload_content_problem(traversal, "docx")

    windows_path = _docx([("word\\..\\outside.txt", b"x")])
    assert "مسار داخلي غير آمن" in upload_content_problem(windows_path, "docx")


def test_docx_rejects_symlink_members():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
        link = zipfile.ZipInfo("word/link")
        link.create_system = 3
        link.external_attr = (0o120777 << 16)
        archive.writestr(link, "target")
    stream.seek(0)
    upload = FileStorage(stream=stream, filename="document.docx")
    assert "روابط الملفات الرمزية" in upload_content_problem(upload, "docx")


def test_docx_rejects_excessive_archive_entry_count():
    entries = [(f"word/extra-{index}.xml", b"x") for index in range(DOCX_MAX_ARCHIVE_ENTRIES)]
    upload = _docx(entries)
    assert "عدد عناصر غير مسموح" in upload_content_problem(upload, "docx")


def test_docx_rejects_oversized_uncompressed_member():
    upload = _docx([
        ("word/oversized.bin", b"Z" * (DOCX_MAX_MEMBER_BYTES + 1)),
    ], compression=zipfile.ZIP_STORED)
    assert "أكبر من الحد المسموح" in upload_content_problem(upload, "docx")


def test_docx_rejects_extreme_compression_ratio():
    upload = _docx([("word/repetitive.xml", b"A" * (2 * 1024 * 1024))])
    assert "نسبة ضغط" in upload_content_problem(upload, "docx")


def test_flask_multipart_parser_has_global_size_part_and_memory_limits():
    assert mintora_app.app.config["MAX_CONTENT_LENGTH"] == mintora_security.MAX_REQUEST_BYTES
    assert mintora_app.app.config["MAX_FORM_PARTS"] == mintora_security.MAX_FORM_PARTS
    assert mintora_app.app.config["MAX_FORM_MEMORY_SIZE"] == mintora_security.MAX_FORM_MEMORY_SIZE
    assert mintora_security.MAX_FORM_PARTS <= 100


def test_invalid_or_nonpositive_security_limit_environment_values_fail_safe(monkeypatch):
    monkeypatch.setenv("MINTORA_MAX_UPLOAD_FILES", "not-a-number")
    assert mintora_security.upload_limit_bytes("MINTORA_MAX_UPLOAD_FILES", 20) == 20
    monkeypatch.setenv("MINTORA_MAX_UPLOAD_FILES", "0")
    assert mintora_security.upload_limit_bytes("MINTORA_MAX_UPLOAD_FILES", 20) == 20
