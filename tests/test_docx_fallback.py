"""Word export fallback tests that do not require the Pandoc executable."""
from docx import Document

import app as mintora_app


def test_markdown_to_docx_works_without_pandoc(tmp_path, monkeypatch):
    original_which = mintora_app.shutil.which
    monkeypatch.setattr(
        mintora_app.shutil,
        "which",
        lambda name: None if name == "pandoc" else original_which(name),
    )
    output = tmp_path / "result.docx"
    markdown = "# تقرير الاختبار\n\nملخص عربي قابل للقراءة.\n\n- العنصر الأول\n- العنصر الثاني\n\n```python\nprint('ok')\n```"

    mintora_app.md_to_docx(markdown, str(output))

    assert output.is_file()
    document = Document(str(output))
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "تقرير الاختبار" in text
    assert "ملخص عربي قابل للقراءة." in text
    assert "العنصر الأول" in text
    assert "print('ok')" in text
    assert any(
        paragraph._p.pPr is not None
        and paragraph._p.pPr.find(
            "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}bidi"
        ) is not None
        for paragraph in document.paragraphs
    )
