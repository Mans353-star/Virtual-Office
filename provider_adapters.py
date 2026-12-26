"""Mockable OpenAI-compatible adapters for OpenRouter and OmniRoute.

Credentials are read only from environment variables. This module has no live
network dependency in tests; callers can inject an opener.
"""
from __future__ import annotations

import json
import os
from urllib.request import Request, urlopen

from provider_usage_capture import capture_provider_usage


class ProviderAdapterError(RuntimeError):
    pass


def _chat_completion(*, provider, model, system, user, api_key, base_url,
                     max_output_tokens=2000, opener=None):
    if not api_key:
        raise ProviderAdapterError(f"{provider} API credential is not configured.")
    if not model or len(str(model)) > 200:
        raise ValueError("A valid provider model id is required.")
    base = str(base_url or "").strip().rstrip("/")
    if not base.startswith("https://") and not (
        provider == "omniroute" and base.startswith("http://127.0.0.1")
    ):
        raise ProviderAdapterError(f"{provider} endpoint must use HTTPS (or loopback HTTP for local OmniRoute).")
    payload = {
        "model": str(model),
        "messages": [
            {"role": "system", "content": str(system)},
            {"role": "user", "content": str(user)},
        ],
        "temperature": 0,
        "max_tokens": int(max_output_tokens),
        "stream": False,
    }
    request = Request(
        base + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + str(api_key),
            "Content-Type": "application/json",
            "Accept": "application/json",
            "HTTP-Referer": os.environ.get("OPENROUTER_HTTP_REFERER", "https://mintora.app")
                if provider == "openrouter" else "https://mintora.app",
            "X-Title": "Mintora",
        },
        method="POST",
    )
    send = opener or urlopen
    try:
        with send(request, timeout=45) as response:
            raw = response.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ProviderAdapterError(f"{provider} response exceeded the safety limit.")
        data = json.loads(raw.decode("utf-8"))
    except ProviderAdapterError:
        raise
    except Exception as exc:
        raise ProviderAdapterError(f"{provider} request failed ({type(exc).__name__}).") from exc
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProviderAdapterError(f"{provider} returned an invalid completion response.")
    message = choices[0].get("message") or {}
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ProviderAdapterError(f"{provider} returned an empty completion.")
    usage = data.get("usage") or {}
    if isinstance(usage, dict) and all(
        isinstance(usage.get(k), int) and not isinstance(usage.get(k), bool) and usage[k] >= 0
        for k in ("prompt_tokens", "completion_tokens")
    ):
        prompt = usage["prompt_tokens"]
        completion = usage["completion_tokens"]
        capture_provider_usage(
            provider=provider,
            model=str(data.get("model") or model),
            input_units=prompt,
            output_units=completion,
            total_units=int(usage.get("total_tokens") or (prompt + completion)),
            provider_request_id=data.get("id"),
        )
    return content


def ask_openrouter(system, user, model=None, files=None, max_output_tokens=2000, *, opener=None):
    if files:
        raise ProviderAdapterError("OpenRouter adapter currently supports text-only tasks.")
    return _chat_completion(
        provider="openrouter",
        model=model,
        system=system,
        user=user,
        api_key=os.environ.get("OPENROUTER_API_KEY", ""),
        base_url=os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
        max_output_tokens=max_output_tokens,
        opener=opener,
    )


def ask_omniroute(system, user, model=None, files=None, max_output_tokens=2000, *, opener=None):
    if files:
        raise ProviderAdapterError("OmniRoute adapter currently supports text-only tasks.")
    return _chat_completion(
        provider="omniroute",
        model=model,
        system=system,
        user=user,
        api_key=os.environ.get("OMNIROUTE_API_KEY", ""),
        base_url=os.environ.get("OMNIROUTE_BASE_URL", ""),
        max_output_tokens=max_output_tokens,
        opener=opener,
    )
