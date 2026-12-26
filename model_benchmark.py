"""Bounded, opt-in model benchmark against deterministic Mintora sandbox goldens."""
from __future__ import annotations

import json
import time
from typing import Callable

BENCHMARK_SUITE = "mintora-model-benchmark-v1"
ALLOWED_PROVIDERS = ("gemini", "openai", "claude", "openrouter", "omniroute")
MAX_OUTPUT_TOKENS = 128

BENCHMARK_CASES = (
    {
        "case_id": "structured_order_extraction",
        "system": (
            "أنت مساعد لاستخراج البيانات. أعد كائن JSON فقط دون Markdown أو شرح. "
            "لا تخمن أي قيمة غير موجودة."
        ),
        "user": (
            "استخرج الحقول order_id وcustomer_name وcity وcurrency وitems_count وtotal من السجل التالي:\n"
            "رقم الطلب MNT-2041. العميل سلمى. المدينة الجيزة. العملة جنيه مصري EGP. "
            "عدد القطع 3. الإجمالي 450 جنيه."
        ),
        "expected": {
            "order_id": "MNT-2041",
            "customer_name": "سلمى",
            "city": "الجيزة",
            "currency": "EGP",
            "items_count": 3,
            "total": 450,
        },
    },
    {
        "case_id": "deterministic_arithmetic",
        "system": (
            "أنت مساعد حسابي. أعد JSON فقط بالمفاتيح subtotal وdiscount وshipping وtotal وcurrency. "
            "احسب بدقة ولا تضف شرحاً."
        ),
        "user": (
            "قيمة المنتجات 480 جنيه. الخصم 10% من قيمة المنتجات. الشحن 35 جنيه. "
            "احسب قيمة الخصم والإجمالي بعد إضافة الشحن. العملة EGP."
        ),
        "expected": {
            "subtotal": 480,
            "discount": 48,
            "shipping": 35,
            "total": 467,
            "currency": "EGP",
        },
    },
    {
        "case_id": "meeting_action_extraction",
        "system": (
            "أنت مساعد لاستخراج قرارات الاجتماعات. أعد JSON فقط بالمفاتيح project وdecision وowner وdeadline. "
            "استخدم القيم المذكورة صراحة ولا تخترع معلومات."
        ),
        "user": (
            "محضر تجريبي: المشروع هو لوحة التقارير. القرار هو إطلاق تجريبي. "
            "المسؤولة ندى. يجب مراجعة تكامل المخزون قبل 10 يناير 2027. "
            "موعد الإطلاق التجريبي 15 يناير 2027."
        ),
        "expected": {
            "project": "لوحة التقارير",
            "decision": "إطلاق تجريبي",
            "owner": "ندى",
            "deadline": "10 يناير 2027",
        },
    },
)


def _normalize(value):
    if isinstance(value, str):
        return " ".join(value.split()).casefold()
    return value


def score_benchmark_output(case: dict, raw_output: str) -> dict:
    """Score only objectively checkable structured fields; never use an LLM judge."""
    try:
        output = json.loads(raw_output)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {
            "case_id": case["case_id"],
            "score": 0,
            "passed": False,
            "output": None,
            "checks": [],
            "error": "invalid_json",
        }
    if not isinstance(output, dict):
        return {
            "case_id": case["case_id"],
            "score": 0,
            "passed": False,
            "output": None,
            "checks": [],
            "error": "json_not_object",
        }
    checks = [
        {
            "field": key,
            "passed": _normalize(output.get(key)) == _normalize(expected),
        }
        for key, expected in case["expected"].items()
    ]
    passed = sum(1 for item in checks if item["passed"])
    score = round(100 * passed / len(checks)) if checks else 0
    return {
        "case_id": case["case_id"],
        "score": score,
        "passed": score == 100,
        "output": output,
        "checks": checks,
        "error": None,
    }


def run_model_benchmark(
    provider: str,
    model: str,
    invoke: Callable,
    consume_usage: Callable,
    clear_usage: Callable,
    *,
    max_output_tokens: int = MAX_OUTPUT_TOKENS,
    minimum_score: int = 80,
    clock: Callable = time.perf_counter,
) -> dict:
    """Run three synthetic cases sequentially, with no retry and a strict output cap."""
    if provider not in ALLOWED_PROVIDERS:
        raise ValueError("Unsupported benchmark provider")
    if not isinstance(model, str) or not model.strip() or len(model) > 200:
        raise ValueError("A valid model identifier is required")
    if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int):
        raise ValueError("Output-token limit must be an integer")
    if not 1 <= max_output_tokens <= MAX_OUTPUT_TOKENS:
        raise ValueError("Benchmark output-token limit cannot exceed 128")
    if isinstance(minimum_score, bool) or not isinstance(minimum_score, int) or not 0 <= minimum_score <= 100:
        raise ValueError("Minimum benchmark score must be between 0 and 100")

    results = []
    latencies = []
    input_units_total = 0
    output_units_total = 0
    usage_complete = True
    stop_reason = None

    for case in BENCHMARK_CASES:
        clear_usage()
        started = clock()
        try:
            raw_output = invoke(
                case["system"],
                case["user"],
                model=model,
                files=None,
                max_output_tokens=max_output_tokens,
            )
            elapsed_ms = max(0, round((clock() - started) * 1000))
            usage = consume_usage()
            result = score_benchmark_output(case, raw_output)
            usage_valid = (
                isinstance(usage, dict)
                and usage.get("provider") == provider
                and usage.get("model") == model
                and isinstance(usage.get("input_units"), int)
                and not isinstance(usage.get("input_units"), bool)
                and usage["input_units"] > 0
                and isinstance(usage.get("output_units"), int)
                and not isinstance(usage.get("output_units"), bool)
                and usage["output_units"] >= 0
                and bool(usage.get("provider_request_id"))
            )
            if usage_valid:
                input_units_total += usage["input_units"]
                output_units_total += usage["output_units"]
            else:
                usage_complete = False
                stop_reason = "usage_metadata_missing_or_invalid"
            result.update({
                "latency_ms": elapsed_ms,
                "usage_valid": usage_valid,
                "input_units": usage.get("input_units") if usage_valid else None,
                "output_units": usage.get("output_units") if usage_valid else None,
                "provider_request_id": usage.get("provider_request_id") if usage_valid else None,
            })
            latencies.append(elapsed_ms)
        except Exception as exc:
            elapsed_ms = max(0, round((clock() - started) * 1000))
            try:
                consume_usage()
            except Exception:
                pass
            usage_complete = False
            stop_reason = "provider_call_failed"
            result = {
                "case_id": case["case_id"],
                "score": 0,
                "passed": False,
                "output": None,
                "checks": [],
                "error": type(exc).__name__,
                "latency_ms": elapsed_ms,
                "usage_valid": False,
                "input_units": None,
                "output_units": None,
                "provider_request_id": None,
            }
            latencies.append(elapsed_ms)
        finally:
            clear_usage()
        results.append(result)
        # Do not make another paid request when usage cannot be attributed.
        if stop_reason:
            break

    quality_score = round(sum(item["score"] for item in results) / len(results)) if results else 0
    ordered_latencies = sorted(latencies)
    p95_index = max(0, min(len(ordered_latencies) - 1, int(0.95 * len(ordered_latencies) + 0.999) - 1))
    suite_complete = len(results) == len(BENCHMARK_CASES)
    return {
        "suite": BENCHMARK_SUITE,
        "provider": provider,
        "model": model,
        "mode": "live_provider_vs_sandbox_golden",
        "calls": len(results),
        "planned_calls": len(BENCHMARK_CASES),
        "suite_complete": suite_complete,
        "stop_reason": stop_reason,
        "retries": 0,
        "parallel_calls": 0,
        "max_output_tokens_per_call": max_output_tokens,
        "minimum_score": minimum_score,
        "quality_score": quality_score,
        "quality_passed": suite_complete and quality_score >= minimum_score,
        "usage_complete": usage_complete,
        "total_input_units": input_units_total,
        "total_output_units": output_units_total,
        "average_latency_ms": round(sum(latencies) / len(latencies)) if latencies else 0,
        "p95_latency_ms": ordered_latencies[p95_index] if ordered_latencies else 0,
        "sandbox_baseline_score": 100,
        "passed": suite_complete and quality_score >= minimum_score and usage_complete,
        "results": results,
    }
