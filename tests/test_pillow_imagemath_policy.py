"""Keep the currently unpatched Pillow ImageMath advisory outside reachable app code."""
from pathlib import Path


def test_runtime_sources_do_not_use_pillow_imagemath():
    root = Path(__file__).resolve().parents[1]
    excluded = {"tests", ".git", ".venv", "venv", "__pycache__"}
    offenders = []
    for source in root.rglob("*.py"):
        if excluded.intersection(source.parts):
            continue
        if "ImageMath" in source.read_text(encoding="utf-8", errors="replace"):
            offenders.append(str(source.relative_to(root)))
    assert offenders == [], (
        "Pillow CVE-2026-137940 is limited to ImageMath integer division/modulo; "
        f"do not add this API while the installed Pillow release remains affected: {offenders}"
    )
