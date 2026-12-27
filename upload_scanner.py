"""Fail-closed malware scanning adapter for uploaded files.

Development defaults to optional scanning; production defaults to required ClamAV.
No shell is used and scanner output is not exposed to clients.
"""
from __future__ import annotations

import os
import shutil
import subprocess


def scan_uploaded_file(path, *, environ=None, runner=subprocess.run, which=shutil.which):
    env = os.environ if environ is None else environ
    production = str(env.get("MINTORA_ENV", "")).strip().lower() == "production"
    mode = str(env.get("MINTORA_UPLOAD_SCAN_MODE") or ("required" if production else "optional")).strip().lower()
    if mode not in {"off", "optional", "required"}:
        return {"clean": False, "status": "configuration_error", "error": "إعداد فحص الملفات غير صالح."}
    if production and mode != "required":
        return {"clean": False, "status": "configuration_error", "error": "بيئة الإنتاج تتطلب فحصاً إلزامياً للملفات؛ لا يمكن تعطيله أو جعله اختيارياً."}
    if mode == "off":
        return {"clean": True, "status": "disabled", "error": None}

    binary = str(env.get("MINTORA_CLAMSCAN_BIN") or "").strip() or which("clamscan")
    if not binary:
        if mode == "required":
            return {"clean": False, "status": "scanner_unavailable", "error": "فحص البرمجيات الضارة غير متاح؛ لم يتم قبول الملف."}
        return {"clean": True, "status": "not_scanned", "error": None}

    try:
        result = runner(
            [binary, "--no-summary", "--infected", os.fspath(path)],
            capture_output=True, text=True, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"clean": False, "status": "scanner_error", "error": "تعذر إكمال فحص أمان الملف؛ لم يتم قبوله."}

    if result.returncode == 0:
        return {"clean": True, "status": "clean", "error": None}
    if result.returncode == 1:
        return {"clean": False, "status": "infected", "error": "تم رفض الملف لاكتشاف محتوى ضار."}
    return {"clean": False, "status": "scanner_error", "error": "تعذر التحقق من سلامة الملف؛ لم يتم قبوله."}
