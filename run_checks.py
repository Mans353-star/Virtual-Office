"""تشغيل كل فحوص المرحلة 1 مرة واحدة:
    py run_checks.py
بيطبع جدول بالنتايج، وبيخرج بكود 1 لو في فحص فشل (عشان يتربط بأي سكريبت لاحقاً).
"""
import importlib.util
import platform
import sys

import quality_gate as qg

REQUIRED = ["flask", "dotenv", "openai", "anthropic", "google", "pandas", "openpyxl", "sympy", "PIL", "docx", "cryptography"]


def environment_report():
    print(f"Python: {platform.python_version()} ({sys.executable})")
    print("الحزم الأساسية:")
    for mod in REQUIRED:
        status = "موجودة" if importlib.util.find_spec(mod) else "ناقصة"
        print(f"  - {mod:<10} {status}")
    print()


def main():
    environment_report()
    report = qg.run_project_checks()
    print("نتايج الفحص:")
    for check in report.checks:
        mark = "PASS" if check.passed else "FAIL"
        print(f"  [{mark}] {check.name}")
    failed = [c for c in report.checks if not c.passed]
    if failed:
        print("\nتفاصيل الفشل:")
        print(report.issues_text())
        return 1
    print("\nكل الفحوص نجحت.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
