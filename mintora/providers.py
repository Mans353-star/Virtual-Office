"""Multi-provider AI client with model tiering, retry, and cooldown fallback."""
from __future__ import annotations
import os, time, threading
from dataclasses import dataclass
from typing import Any
import requests

@dataclass(frozen=True)
class ProviderConfig:
    name: str
    api_key_env: str
    base_url: str
    balanced_model: str
    strong_model: str
    fast_model: str

PROVIDERS = {
    "anthropic": ProviderConfig("anthropic", "ANTHROPIC_API_KEY", "https://api.anthropic.com/v1/messages",
        os.getenv("ANTHROPIC_MODEL_BALANCED", "claude-sonnet-4-5"),
        os.getenv("ANTHROPIC_MODEL_STRONG", "claude-opus-4-5"),
        os.getenv("ANTHROPIC_MODEL_FAST", "claude-haiku-4-5")),
    "openai": ProviderConfig("openai", "OPENAI_API_KEY", "https://api.openai.com/v1/chat/completions",
        os.getenv("OPENAI_MODEL_BALANCED", "gpt-4.1"),
        os.getenv("OPENAI_MODEL_STRONG", "o3"),
        os.getenv("OPENAI_MODEL_FAST", "gpt-4.1-mini")),
    "gemini": ProviderConfig("gemini", "GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/models",
        os.getenv("GEMINI_MODEL_BALANCED", "gemini-2.5-flash"),
        os.getenv("GEMINI_MODEL_STRONG", "gemini-2.5-pro"),
        os.getenv("GEMINI_MODEL_FAST", "gemini-2.5-flash-lite")),
}
FALLBACK_ORDER = [p.strip() for p in os.getenv("FALLBACK_ORDER", "anthropic,openai,gemini").split(",") if p.strip() in PROVIDERS]
if not FALLBACK_ORDER: FALLBACK_ORDER = ["anthropic", "openai", "gemini"]

class ProviderError(RuntimeError):
    def __init__(self, provider: str, message: str, status_code: int | None = None):
        super().__init__(message); self.provider = provider; self.status_code = status_code

class ProviderPool:
    def __init__(self, cooldown_seconds: int = 60, timeout_seconds: int = 90):
        self.cooldown_seconds = cooldown_seconds; self.timeout_seconds = timeout_seconds
        self._cooldowns: dict[str, float] = {}; self._lock = threading.Lock(); self._session = requests.Session()
    def _available(self, name):
        with self._lock: return self._cooldowns.get(name, 0) <= time.monotonic()
    def _cooldown(self, name):
        with self._lock: self._cooldowns[name] = time.monotonic() + self.cooldown_seconds
    @staticmethod
    def _model(c, tier): return {"strong": c.strong_model, "fast": c.fast_model}.get(tier, c.balanced_model)
    def _post(self, name, config, model, system, prompt):
        key = os.getenv(config.api_key_env)
        if not key: raise ProviderError(name, f"Missing {config.api_key_env}")
        if name == "anthropic":
            r = self._session.post(config.base_url,
                headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={"model": model, "max_tokens": 4096, "system": [{"type":"text","text":system,"cache_control":{"type":"ephemeral"}}], "messages": [{"role": "user", "content": prompt}]}, timeout=self.timeout_seconds)
            if r.status_code >= 400: raise ProviderError(name, f"Provider HTTP {r.status_code}", r.status_code)
            return "\n".join(x.get("text", "") for x in r.json().get("content", []) if x.get("type") == "text")
        if name == "openai":
            r = self._session.post(config.base_url, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": model, "prompt_cache_key": "mintora-system-v1", "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}, timeout=self.timeout_seconds)
            if r.status_code >= 400: raise ProviderError(name, f"Provider HTTP {r.status_code}", r.status_code)
            return r.json()["choices"][0]["message"]["content"]
        r = self._session.post(f"{config.base_url}/{model}:generateContent", params={"key": key},
            json={"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": [{"text": prompt}]}]}, timeout=self.timeout_seconds)
        if r.status_code >= 400: raise ProviderError(name, f"Provider HTTP {r.status_code}", r.status_code)
        return "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"])
    def generate(self, system: str, prompt: str, tier: str = "balanced", preferred: str | None = None) -> dict[str, Any]:
        order = ([preferred] if preferred in PROVIDERS else []) + [p for p in FALLBACK_ORDER if p != preferred]
        errors = []
        for name in order:
            if not self._available(name): errors.append(f"{name}:cooldown"); continue
            config = PROVIDERS[name]; model = self._model(config, tier)
            try:
                output = self._post(name, config, model, system, prompt)
                if not isinstance(output, str) or not output.strip(): raise ProviderError(name, "Empty provider response")
                return {"provider": name, "model": model, "output": output}
            except (ProviderError, requests.RequestException, ValueError, KeyError, IndexError) as exc:
                status = exc.status_code if isinstance(exc, ProviderError) else None
                if status == 429 or (status is not None and status >= 500) or status is None: self._cooldown(name)
                errors.append(f"{name}:{type(exc).__name__}")
        raise ProviderError("pool", "All AI providers failed or unavailable: " + ", ".join(errors))

provider_pool = ProviderPool()
