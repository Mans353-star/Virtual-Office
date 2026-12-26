import sys
import types
from types import SimpleNamespace

import app as mintora_app


def test_openai_benchmark_client_disables_sdk_retries(monkeypatch):
    captured = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            captured["client"] = kwargs
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **_kwargs: SimpleNamespace(
                        id="openai-benchmark-request",
                        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                        choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))],
                    )
                )
            )

    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=FakeOpenAI))
    monkeypatch.setenv("OPENAI_API_KEY", "test-only-key")
    monkeypatch.setenv("MINTORA_LIVE_BENCHMARK", "true")
    mintora_app.clear_provider_usage()
    assert mintora_app.ask_openai("system", "user", model="test-model", max_output_tokens=128) == "{}"
    assert captured["client"]["max_retries"] == 0
    assert captured["client"]["timeout"] == 45
    mintora_app.clear_provider_usage()


def test_claude_benchmark_client_disables_sdk_retries_and_sampling(monkeypatch):
    captured = {}

    class FakeAnthropic:
        def __init__(self, **kwargs):
            captured["client"] = kwargs
            self.messages = SimpleNamespace(
                create=lambda **kwargs: (
                    captured.update(message=kwargs)
                    or SimpleNamespace(
                        id="claude-benchmark-request",
                        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
                        content=[SimpleNamespace(text="{}")],
                    )
                )
            )

    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=FakeAnthropic))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only-key")
    monkeypatch.setenv("MINTORA_LIVE_BENCHMARK", "true")
    mintora_app.clear_provider_usage()
    assert mintora_app.ask_claude("system", "user", model="test-model", max_output_tokens=128) == "{}"
    assert captured["client"]["max_retries"] == 0
    assert captured["client"]["timeout"] == 45
    assert captured["message"]["temperature"] == 0
    mintora_app.clear_provider_usage()


def test_gemini_benchmark_client_sets_one_attempt_and_zero_temperature(monkeypatch):
    captured = {}

    class HttpRetryOptions:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class HttpOptions:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class GenerateContentConfig:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class FakeClient:
        def __init__(self, **kwargs):
            captured["client"] = kwargs
            self.models = SimpleNamespace(
                generate_content=lambda **kwargs: (
                    captured.update(generation=kwargs)
                    or SimpleNamespace(
                        text="{}",
                        response_id="gemini-benchmark-request",
                        usage_metadata=SimpleNamespace(
                            prompt_token_count=10,
                            candidates_token_count=5,
                            total_token_count=15,
                            cached_content_token_count=0,
                        ),
                    )
                )
            )

    google_module = types.ModuleType("google")
    genai_module = types.ModuleType("google.genai")
    types_module = types.ModuleType("google.genai.types")
    genai_module.Client = FakeClient
    genai_module.types = types_module
    google_module.genai = genai_module
    types_module.HttpRetryOptions = HttpRetryOptions
    types_module.HttpOptions = HttpOptions
    types_module.GenerateContentConfig = GenerateContentConfig
    monkeypatch.setitem(sys.modules, "google", google_module)
    monkeypatch.setitem(sys.modules, "google.genai", genai_module)
    monkeypatch.setitem(sys.modules, "google.genai.types", types_module)
    monkeypatch.setenv("GEMINI_API_KEY", "test-only-key")
    monkeypatch.setenv("MINTORA_LIVE_BENCHMARK", "true")
    mintora_app.clear_provider_usage()
    assert mintora_app.ask_gemini("system", "user", model="test-model", max_output_tokens=128) == "{}"
    assert captured["client"]["http_options"].retry_options.attempts == 1
    assert captured["client"]["http_options"].timeout == 45000
    assert captured["generation"]["config"].temperature == 0
    mintora_app.clear_provider_usage()



def test_paid_live_provider_workflow_requires_explicit_provider_selection_and_security_branch():
    from pathlib import Path

    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "mintora-v6-quality.yml"
    ).read_text(encoding="utf-8")
    assert workflow.count("github.ref == 'refs/heads/mintora-security-audit-hardening'") == 2
    assert "vars.MINTORA_LIVE_PROVIDERS || 'gemini'" not in workflow
    for provider in ("gemini", "openai", "claude", "openrouter", "omniroute"):
        assert f",{provider}," in workflow
