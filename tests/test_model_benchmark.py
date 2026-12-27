import json

import pytest

from model_benchmark import (
    BENCHMARK_CASES,
    run_model_benchmark,
    score_benchmark_output,
)


def _usage(provider, model, index):
    return {
        "provider": provider,
        "model": model,
        "input_units": 40 + index,
        "output_units": 12 + index,
        "provider_request_id": f"request-{index}",
    }


def test_benchmark_runs_three_cases_sequentially_and_compares_with_golden_baseline():
    state = {"index": 0, "usage": None}
    calls = []

    def clear():
        state["usage"] = None

    def invoke(system, user, *, model, files, max_output_tokens):
        index = state["index"]
        state["index"] += 1
        calls.append((model, files, max_output_tokens, user))
        case = BENCHMARK_CASES[index]
        state["usage"] = _usage("ollama_local", model, index)
        return json.dumps(case["expected"], ensure_ascii=False)

    def consume():
        value = state["usage"]
        state["usage"] = None
        return value

    report = run_model_benchmark(
        "ollama_local", "test-model", invoke, consume, clear,
        clock=iter([0.0, 0.1, 1.0, 1.2, 2.0, 2.3]).__next__,
    )

    assert len(calls) == 3
    assert all(call[0] == "test-model" and call[1] is None and call[2] == 128 for call in calls)
    assert report["calls"] == 3
    assert report["retries"] == 0
    assert report["parallel_calls"] == 0
    assert report["quality_score"] == 100
    assert report["sandbox_baseline_score"] == 100
    assert report["usage_complete"] is True
    assert report["total_input_units"] == 123
    assert report["total_output_units"] == 39
    assert report["passed"] is True


def test_benchmark_detects_incorrect_fields_and_invalid_json():
    case = BENCHMARK_CASES[0]
    output = dict(case["expected"])
    output["total"] = 451
    result = score_benchmark_output(case, json.dumps(output, ensure_ascii=False))
    assert result["passed"] is False
    assert result["score"] < 100
    assert next(item for item in result["checks"] if item["field"] == "total")["passed"] is False
    assert score_benchmark_output(case, "not json")["error"] == "invalid_json"


def test_benchmark_stops_after_first_call_when_native_usage_metadata_is_missing():
    calls = []

    def invoke(*_args, **_kwargs):
        calls.append(1)
        return json.dumps(BENCHMARK_CASES[0]["expected"], ensure_ascii=False)

    report = run_model_benchmark(
        "ollama_local", "test-model", invoke, lambda: None, lambda: None,
    )
    assert len(calls) == 1
    assert report["calls"] == 1
    assert report["planned_calls"] == 3
    assert report["suite_complete"] is False
    assert report["stop_reason"] == "usage_metadata_missing_or_invalid"
    assert report["quality_score"] == 100
    assert report["usage_complete"] is False
    assert report["passed"] is False


def test_benchmark_stops_after_first_provider_error_without_retrying():
    calls = []

    def invoke(*_args, **_kwargs):
        calls.append(1)
        raise TimeoutError("synthetic timeout")

    report = run_model_benchmark(
        "ollama_local", "test-model", invoke, lambda: None, lambda: None,
    )
    assert len(calls) == 1
    assert report["calls"] == 1
    assert report["suite_complete"] is False
    assert report["stop_reason"] == "provider_call_failed"
    assert report["results"][0]["error"] == "TimeoutError"
    assert report["passed"] is False


@pytest.mark.parametrize("limit", [0, 129, True, 256])
def test_benchmark_refuses_unsafe_output_token_limits(limit):
    with pytest.raises(ValueError):
        run_model_benchmark(
            "ollama_local", "test-model", lambda *_a, **_k: "{}",
            lambda: {}, lambda: None, max_output_tokens=limit,
        )


def test_benchmark_refuses_unknown_provider_and_unbounded_score():
    with pytest.raises(ValueError):
        run_model_benchmark("unknown", "model", lambda *_a, **_k: "{}", lambda: {}, lambda: None)
    with pytest.raises(ValueError):
        run_model_benchmark(
            "ollama_local", "model", lambda *_a, **_k: "{}",
            lambda: {}, lambda: None, minimum_score=101,
        )



def test_benchmark_engine_allows_only_the_local_free_model_runner():
    from model_benchmark import ALLOWED_PROVIDERS

    assert ALLOWED_PROVIDERS == ("ollama_local",)
    for hosted_provider in ("gemini", "openai", "claude", "openrouter", "omniroute"):
        with pytest.raises(ValueError):
            run_model_benchmark(
                hosted_provider, "model", lambda *_a, **_k: "{}",
                lambda: {}, lambda: None,
            )
