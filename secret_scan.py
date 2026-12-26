"""Static scan of tracked repository files for accidentally committed credentials."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

SECRET_PATTERNS = (
    ("Google API key", re.compile(r"AIza[0-9A-Za-z_-]{35}")),
    ("OpenAI-style API key", re.compile(r"sk-(?:proj-|live-|svcacct-)?[A-Za-z0-9_-]{24,}")),
    ("OpenRouter API key", re.compile(r"sk-or-v1-[0-9a-fA-F]{48,}")),
    ("GitHub token", re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Slack token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{20,}")),
    ("Private key material", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
)
WORKFLOW_SECRET_REFERENCE = re.compile(r"\$\{\{\s*" + r"secrets\.", re.IGNORECASE)


def scan_content(path: str, content: str) -> list[str]:
    findings = []
    normalized = Path(path).as_posix()
    basename = Path(normalized).name
    if basename == ".env" or (
        basename.startswith(".env.")
        and not basename.endswith(".example")
    ):
        findings.append("tracked private environment file")
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(content):
            findings.append(label)
    if normalized.startswith(".github/workflows/") and WORKFLOW_SECRET_REFERENCE.search(content):
        findings.append("GitHub Actions secret reference")
    return findings


def scan_tracked_files(root: Path) -> list[tuple[str, str]]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    paths = [
        item.decode("utf-8", errors="strict")
        for item in result.stdout.split(b"\0")
        if item
    ]
    findings = []
    for relative in paths:
        path = root / relative
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for finding in scan_content(relative, content):
            findings.append((relative, finding))
    return findings


def main() -> int:
    root = Path(__file__).resolve().parent
    findings = scan_tracked_files(root)
    if findings:
        for path, finding in findings:
            print(f"FAIL: {path}: {finding}")
        print(f"Secret scan failed: {len(findings)} finding(s). Values are not printed.")
        return 1
    print("PASS: tracked repository files contain no recognized credential patterns or private .env files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
