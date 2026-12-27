"""اختبارات بوابة الجودة. الاختبارات دي مش محتاجة ruff ولا bandit."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import quality_gate as qg  # noqa: E402


def _report(passed, output=""):
    return qg.GateReport([qg.CheckResult("fake", passed, output)])


def test_empty_report_is_not_passed():
    assert qg.GateReport().passed is False


def test_all_checks_passed():
    r = qg.GateReport([qg.CheckResult("a", True), qg.CheckResult("b", True)])
    assert r.passed is True


def test_one_failed_check_fails_report():
    r = qg.GateReport([qg.CheckResult("a", True), qg.CheckResult("b", False, "err")])
    assert r.passed is False
    assert "[b] err" in r.issues_text()


def test_syntax_check_catches_broken_code():
    assert qg.syntax_check("def f(:\n    pass").passed is False


def test_syntax_check_accepts_valid_code():
    assert qg.syntax_check("x = 1").passed is True


def test_check_source_stops_after_syntax_failure():
    report = qg.check_source("def f(:\n    pass")
    assert len(report.checks) == 1
    assert report.checks[0].name == "syntax"
    assert report.passed is False


def test_repair_loop_fixes_after_feedback():
    seen = []

    def check(src):
        ok = "FIXED" in src
        return _report(ok, "" if ok else "missing FIXED")

    def repair(src, issues):
        seen.append(issues)
        return src + "\n# FIXED"

    result = qg.repair_loop("x = 1", repair, max_attempts=3, check_fn=check)
    assert result.passed is True
    assert result.attempts == 1
    assert "missing FIXED" in seen[0]


def test_repair_loop_gives_up_after_max_attempts():
    result = qg.repair_loop(
        "x", lambda s, i: s, max_attempts=2, check_fn=lambda s: _report(False, "bad"),
    )
    assert result.passed is False
    assert result.attempts == 2


def test_repair_loop_does_not_repair_when_already_passing():
    calls = []
    result = qg.repair_loop(
        "x", lambda s, i: calls.append(i) or s, check_fn=lambda s: _report(True),
    )
    assert result.passed is True
    assert result.attempts == 0
    assert calls == []
