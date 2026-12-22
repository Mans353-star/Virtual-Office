#!/usr/bin/env python3
"""Local secret exposure scanner. Prints file/line and secret type only, never the match."""
from pathlib import Path
import re, sys
ROOT=Path(sys.argv[1] if len(sys.argv)>1 else ".").resolve()
SKIP={".git",".venv","node_modules","__pycache__"}
PATTERNS=[
 ("OpenAI", re.compile(r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}")),
 ("Anthropic", re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")),
 ("Google API key", re.compile(r"AIza[0-9A-Za-z_-]{30,}")),
 ("Private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
]
found=[]
for path in ROOT.rglob("*"):
    if not path.is_file() or any(part in SKIP for part in path.parts): continue
    if path.stat().st_size > 5_000_000: continue
    try: text=path.read_text(errors="ignore")
    except OSError: continue
    for no,line in enumerate(text.splitlines(),1):
        for kind,pattern in PATTERNS:
            if pattern.search(line): found.append((str(path.relative_to(ROOT)),no,kind))
for path,no,kind in found: print(f"POTENTIAL_SECRET type={kind} file={path} line={no}")
print(f"scan_complete findings={len(found)}")
# Detection is not provider revocation. Any finding must trigger provider-console/API revocation,
# replacement through the approved secret manager, deployment, and verification.
sys.exit(1 if found else 0)
