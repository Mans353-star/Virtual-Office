"""بوابة جودة الكود قبل الاعتماد.

المبدأ: fail-closed. أي أداة مش متنصبة أو بتفشل = الكود مش معتمد.
البوابة مش بتعتمد الكود بنفسها؛ بتقول "نجح" أو "فشل" + التقرير.
الإصلاح التلقائي بياخد دالة repair_fn من برا (مثلاً وكيل AI)، ومش بيتصل بأي خدمة.
"""
from __future__ import annotations

import ast
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Callable, Optional

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
RUFF_CONFIG = os.path.join(PROJECT_DIR, "ruff.toml")
TIMEOUT_SECONDS = 180


@dataclass
class CheckResult:
    name: str
    passed: bool
    output: str = ""


@dataclass
class GateReport:
    checks: list = field(default_factory=list)

    @property
    def passed(self) -> bool:
        # لو مفيش ولا فحص اتعمل، ده فشل (fail-closed)
        return bool(self.checks) and all(c.passed for c in self.checks)

    def issues_text(self) -> str:
        """تقرير الأخطاء بصيغة نصية عشان يتبعت لوكيل الإصلاح."""
        lines = [f"[{c.name}] {c.output.strip()}" for c in self.checks if not c.passed]
        return "\n".join(lines)


@dataclass
class RepairResult:
    source: str
    passed: bool
    attempts: int
    report: GateReport


def _missing_tool(module: str) -> Optional[str]:
    if importlib.util.find_spec(module) is None:
        return f"الأداة {module} مش متنصبة. شغّل: pip install -r requirements-dev.txt"
    return None


def _run(args: list[str], cwd: str = PROJECT_DIR) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            args, cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return False, "انتهى الوقت المحدد للفحص"
    out = (proc.stdout + proc.stderr).strip()
    return proc.returncode == 0, out


def syntax_check(source: str) -> CheckResult:
    """فحص الصياغة بدون أي أداة خارجية."""
    try:
        ast.parse(source)
        return CheckResult("syntax", True, "")
    except SyntaxError as exc:
        return CheckResult("syntax", False, f"سطر {exc.lineno}: {exc.msg}")


def _with_temp_file(source: str, fn: Callable[[str], CheckResult]) -> CheckResult:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "snippet.py")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(source)
        return fn(path)


def lint_check(path: str) -> CheckResult:
    missing = _missing_tool("ruff")
    if missing:
        return CheckResult("lint", False, missing)
    ok, out = _run([sys.executable, "-m", "ruff", "check", "--config", RUFF_CONFIG, path])
    return CheckResult("lint", ok, out)


def security_check(path: str) -> CheckResult:
    """bandit بيفشل بس على الخطورة العالية (-lll). الباقي بيتعرض كتحذير في run_checks."""
    missing = _missing_tool("bandit")
    if missing:
        return CheckResult("security", False, missing)
    ok, out = _run([sys.executable, "-m", "bandit", "-q", "-lll", path])
    return CheckResult("security", ok, out)


def check_source(source: str) -> GateReport:
    """فحص كود (سنيبت) قبل اعتماده: صياغة، ثم lint، ثم أمان."""
    report = GateReport([syntax_check(source)])
    if not report.checks[0].passed:
        return report  # مفيش فايدة من باقي الفحوص على كود مش بيتقرأ
    report.checks.append(_with_temp_file(source, lint_check))
    report.checks.append(_with_temp_file(source, security_check))
    return report


def run_project_checks(project_dir: str = PROJECT_DIR) -> GateReport:
    """فحص المشروع كله: lint + أمان + اختبارات الوحدة."""
    report = GateReport()
    targets = [
        os.path.join(project_dir, f)
        for f in ("app.py", "mintora_security.py", "mintora_tenants.py", "mintora_env.py", "mintora_backup.py", "env_check.py", "wsgi.py", "quality_gate.py", "run_checks.py", "cloud_access.py", "media_proxy.py", "search_index.py", "office_reference_registry.py", "media_worker.py", "google_drive_adapter.py", "seed_demo_tenants.py", "gmail_account_access.py",
         "gmail_oauth.py", "gmail_api.py", "agent_profile_registry.py", "storage_backend.py", "sandbox_runtime.py", "compliance_audit.py", "supervisor_agent.py", "tests")
    ]

    missing = _missing_tool("ruff")
    if missing:
        report.checks.append(CheckResult("lint", False, missing))
    else:
        ok, out = _run([sys.executable, "-m", "ruff", "check", "--config", RUFF_CONFIG, *targets], project_dir)
        report.checks.append(CheckResult("lint", ok, out))

    missing = _missing_tool("bandit")
    if missing:
        report.checks.append(CheckResult("security", False, missing))
    else:
        ok, out = _run([sys.executable, "-m", "bandit", "-q", "-lll", *targets], project_dir)
        report.checks.append(CheckResult("security", ok, out))

    missing = _missing_tool("pytest")
    if missing:
        report.checks.append(CheckResult("unit_tests", False, missing))
    else:
        ok, out = _run([sys.executable, "-m", "pytest", "-q", os.path.join(project_dir, "tests")], project_dir)
        report.checks.append(CheckResult("unit_tests", ok, out))
    return report


def repair_loop(
    source: str,
    repair_fn: Callable[[str, str], str],
    max_attempts: int = 3,
    check_fn: Optional[Callable[[str], GateReport]] = None,
) -> RepairResult:
    """فحص ثم إصلاح بناءً على تقرير الخطأ، لحد ما ينجح أو يوصل لأقصى محاولات.

    repair_fn(source, issues_text) -> source جديد.
    مش بتعتمد الكود أبداً؛ النتيجة passed بتقول بس إن الفحص نجح.
    """
    check = check_fn or check_source
    attempts = 0
    current = source
    while True:
        report = check(current)
        if report.passed:
            return RepairResult(current, True, attempts, report)
        if attempts >= max_attempts:
            return RepairResult(current, False, attempts, report)
        current = repair_fn(current, report.issues_text())
        attempts += 1
