from pathlib import Path
import importlib.util

import pytest


def test_benchmark_workflow_is_free_local_only_and_has_zero_paid_api_secrets():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "mintora-v6-quality.yml"
    ).read_text(encoding="utf-8")

    assert "secrets." not in workflow
    assert "GEMINI_API_KEY" not in workflow
    assert "OPENAI_API_KEY" not in workflow
    assert "ANTHROPIC_API_KEY" not in workflow
    assert "OPENROUTER_API_KEY" not in workflow
    assert "OMNIROUTE_API_KEY" not in workflow
    assert "MINTORA_LIVE_PROVIDERS" not in workflow
    assert "MINTORA_LIVE_BENCHMARK_CONFIRM" not in workflow
    assert "I_ACCEPT_PROVIDER_COSTS" not in workflow

    assert "ollama/ollama:0.6.8" in workflow
    assert "qwen2.5:1.5b" in workflow
    assert "MINTORA_FREE_LOCAL_MODEL_DIGEST" in workflow
    assert "sha256:[0-9a-f]{64}" in workflow
    assert "free-local-model-benchmark" in workflow
    assert "tests/test_live_model_benchmark.py" in workflow
    assert "github.ref == 'refs/heads/mintora-security-audit-hardening'" in workflow


def test_live_benchmark_test_contains_no_hosted_provider_or_api_key_path():
    live_test = (
        Path(__file__).resolve().parents[1]
        / "tests"
        / "test_live_model_benchmark.py"
    ).read_text(encoding="utf-8")

    for forbidden in (
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENROUTER_API_KEY",
        "OMNIROUTE_API_KEY",
        "MINTORA_LIVE_PROVIDERS",
        "https://",
        "I_ACCEPT_PROVIDER_COSTS",
    ):
        assert forbidden not in live_test
    assert "127.0.0.1:11434" in live_test
    assert "timeout=45" in live_test
    assert "num_predict" in live_test



def _load_free_local_benchmark_module():
    path = Path(__file__).with_name("test_live_model_benchmark.py")
    spec = importlib.util.spec_from_file_location("free_local_benchmark_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_free_local_benchmark_skips_before_model_lookup_without_verified_digest(monkeypatch):
    module = _load_free_local_benchmark_module()
    calls = []
    monkeypatch.setenv("MINTORA_FREE_LOCAL_BENCHMARK", "true")
    monkeypatch.delenv("MINTORA_FREE_LOCAL_MODEL_DIGEST", raising=False)
    monkeypatch.setattr(module, "_local_model_digest", lambda: calls.append("lookup"))

    with pytest.raises(pytest.skip.Exception):
        module.test_free_local_model_benchmark_against_sandbox_golden_cases()

    assert calls == []


def test_free_local_benchmark_skips_before_inference_when_digest_mismatches(monkeypatch):
    module = _load_free_local_benchmark_module()
    calls = []
    monkeypatch.setenv("MINTORA_FREE_LOCAL_BENCHMARK", "true")
    monkeypatch.setenv("MINTORA_FREE_LOCAL_MODEL_DIGEST", "sha256:" + "0" * 64)
    monkeypatch.setattr(module, "_local_model_digest", lambda: "sha256:" + "1" * 64)
    monkeypatch.setattr(module, "run_model_benchmark", lambda *_a, **_k: calls.append("inference"))

    with pytest.raises(pytest.skip.Exception):
        module.test_free_local_model_benchmark_against_sandbox_golden_cases()

    assert calls == []
