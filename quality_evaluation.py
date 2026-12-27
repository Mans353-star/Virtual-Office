"""Strict validation for AI quality-monitor detection output."""


class QualityDetectionError(ValueError):
    """Raised when a quality evaluator omits required detection evidence."""


def validate_detection_result(result):
    """Return validated detection flags and evidence; never treat missing evidence as a clean review."""
    if not isinstance(result, dict):
        raise QualityDetectionError("quality evaluator result must be an object")
    hallucination = result.get("hallucination_flag")
    critical_error = result.get("critical_error")
    if not isinstance(hallucination, bool) or not isinstance(critical_error, bool):
        raise QualityDetectionError("quality evaluator must provide explicit boolean detection flags")
    evidence = result.get("evidence")
    if not isinstance(evidence, str) or not evidence.strip():
        raise QualityDetectionError("quality evaluator must provide non-empty review evidence")
    return {
        "hallucination_flag": hallucination,
        "critical_error": critical_error,
        "evidence": evidence.strip()[:1500],
    }
