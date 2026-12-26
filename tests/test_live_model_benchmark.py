"""Free-only local Ollama benchmark; never calls a hosted AI provider."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
import uuid

import pytest

from model_benchmark import run_model_benchmark

MODEL = "qwen2.5:1.5b-instruct"
OLLAMA_BASE = "http://127.0.0.1:11434"
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_usage = None


def _local_model_digest():
    request = urllib.request.Request(f"{OLLAMA_BASE}/api/tags", method="GET")
    with urllib.request.urlopen(request, timeout=5) as response:
        payload = json.loads(response.read().decode("utf-8"))
    for item in payload.get("models", []):
        if item.get("name") == MODEL:
            return item.get("digest")
    return None


def _invoke(system, user, *, model, files, max_output_tokens):
    global _usage
    if model != MODEL:
        raise ValueError("Only the pinned local free model is allowed.")
    if files is not None:
        raise ValueError("The free local benchmark accepts synthetic text only.")
    if not 1 <= max_output_tokens <= 128:
        raise ValueError("The local benchmark output limit cannot exceed 128 tokens.")

    body = json.dumps({
        "model": MODEL,
        "system": system,
        "prompt": user,
        "stream": False,
        "format": "json",
        "keep_alive": "5m",
        "options": {
            "num_predict": max_output_tokens,
            "num_ctx": 4096,
            "temperature": 0,
            "top_p": 1,
        },
    }).encode("utf-8")
    request = urllib.request.Request(
        f"{OLLAMA_BASE}/api/generate",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # One localhost request, no retry, with a strict 45-second deadline.
    with urllib.request.urlopen(request, timeout=45) as response:
        payload = json.loads(response.read().decode("utf-8"))

    if payload.get("done") is not True or payload.get("model") != MODEL:
        raise RuntimeError("Local model returned an incomplete or mismatched response.")
    input_units = payload.get("prompt_eval_count")
    output_units = payload.get("eval_count")
    if (
        isinstance(input_units, bool) or not isinstance(input_units, int) or input_units <= 0
        or isinstance(output_units, bool) or not isinstance(output_units, int) or output_units < 0
    ):
        raise RuntimeError("Ollama did not return valid local token-usage counters.")

    _usage = {
        "provider": "ollama_local",
        "model": MODEL,
        "input_units": input_units,
        "output_units": output_units,
        # Local trace ID only; no remote provider request or billing ID exists.
        "provider_request_id": f"local-execution-{uuid.uuid4()}",
    }
    return payload.get("response", "")


def _consume_usage():
    global _usage
    result = _usage
    _usage = None
    return result


def _clear_usage():
    global _usage
    _usage = None


def test_free_local_model_benchmark_against_sandbox_golden_cases():
    if os.environ.get("MINTORA_FREE_LOCAL_BENCHMARK", "").strip().lower() != "true":
        pytest.skip("Free local benchmark skipped: no verified local model setup was provided.")

    expected_digest = os.environ.get("MINTORA_FREE_LOCAL_MODEL_DIGEST", "").strip()
    if not DIGEST_RE.fullmatch(expected_digest):
        pytest.skip("Free local benchmark skipped: a verified SHA-256 model digest is missing.")

    try:
        actual_digest = _local_model_digest()
    except (OSError, urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError):
        pytest.skip("Free local benchmark skipped: local Ollama service is unavailable.")
    if actual_digest != expected_digest:
        pytest.skip(
            "Free local benchmark skipped: installed model digest does not match the verified pin."
        )

    report = run_model_benchmark(
        "ollama_local",
        MODEL,
        _invoke,
        _consume_usage,
        _clear_usage,
        max_output_tokens=128,
        minimum_score=80,
    )
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    assert report["calls"] <= 3
    assert report["planned_calls"] == 3
    assert report["retries"] == 0
    assert report["parallel_calls"] == 0
    assert report["max_output_tokens_per_call"] == 128
    assert report["passed"], (
        f"Local free model benchmark failed: "
        f"quality={report['quality_score']} usage_complete={report['usage_complete']} "
        f"stop_reason={report['stop_reason']}"
    )
