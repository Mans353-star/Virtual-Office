"""Read-only OpenRouter text-model catalog with live provider pricing metadata."""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from urllib.error import URLError
from urllib.request import Request, urlopen


_MODELS_URL = "https://openrouter.ai/api/v1/models"
_CACHE_LOCK = threading.Lock()
_CACHE = {"expires_at": 0.0, "models": None, "retrieved_at": None}


def _number(value):
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed >= 0 and parsed < float("inf") else None


def normalize_model(item):
    if not isinstance(item, dict):
        return None
    model_id = str(item.get("id") or "").strip()
    if not model_id or len(model_id) > 200:
        return None
    architecture = item.get("architecture") if isinstance(item.get("architecture"), dict) else {}
    outputs = architecture.get("output_modalities") or []
    inputs = architecture.get("input_modalities") or []
    supports_text = "text" in outputs
    pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else {}
    prompt = _number(pricing.get("prompt"))
    completion = _number(pricing.get("completion"))
    if prompt is None or completion is None:
        return None
    return {
        "provider": "openrouter",
        "model": model_id,
        "label": str(item.get("name") or model_id)[:240],
        "description": str(item.get("description") or "")[:1000],
        "context_length": int(item.get("context_length") or 0) if str(item.get("context_length") or "0").isdigit() else 0,
        "input_modalities": [str(x) for x in inputs if isinstance(x, str)],
        "output_modalities": [str(x) for x in outputs if isinstance(x, str)],
        "pricing": {
            "prompt_usd_per_token": prompt,
            "completion_usd_per_token": completion,
            "prompt_usd_per_million": round(prompt * 1_000_000, 8),
            "completion_usd_per_million": round(completion * 1_000_000, 8),
        },
        "free": prompt == 0 and completion == 0,
        **(classify_free_model(model_id, item.get("name"), item.get("description")) if prompt == 0 and completion == 0 else {}),
        "request_mode": "text_only" if supports_text else "unsupported",
        "execution_enabled": supports_text,
        "supports_file_upload": False,
        "pricing_source": "openrouter_live_catalog",
        "pricing_is_mintora_tariff": False,
    }


def fetch_openrouter_models(*, force_refresh=False, opener=None, now=None):
    """Return the current text model catalog; cache briefly to avoid per-request API calls."""
    current = time.time() if now is None else float(now)
    with _CACHE_LOCK:
        if not force_refresh and _CACHE["models"] is not None and current < _CACHE["expires_at"]:
            return [dict(item) for item in _CACHE["models"]]
    request = Request(
        _MODELS_URL,
        headers={"Accept": "application/json", "User-Agent": "Mintora-Model-Catalog/1.0"},
        method="GET",
    )
    open_request = opener or urlopen
    try:
        with open_request(request, timeout=12) as response:
            raw = response.read(12 * 1024 * 1024 + 1)
        if len(raw) > 12 * 1024 * 1024:
            raise ValueError("OpenRouter catalog response exceeded the safety limit.")
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, URLError, TimeoutError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("تعذر تحديث كتالوج موديلات OpenRouter حاليًا.") from exc
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError("استجابة كتالوج OpenRouter غير متوقعة.")
    models = [item for item in (normalize_model(row) for row in rows) if item]
    retrieved_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for item in models:
        item["pricing_retrieved_at"] = retrieved_at
    models.sort(key=lambda item: (not item["free"], item["label"].casefold(), item["model"]))
    with _CACHE_LOCK:
        _CACHE["models"] = models
        _CACHE["retrieved_at"] = retrieved_at
        _CACHE["expires_at"] = current + 300
    return [dict(item) for item in models]


def clear_catalog_cache():
    with _CACHE_LOCK:
        _CACHE["models"] = None
        _CACHE["retrieved_at"] = None
        _CACHE["expires_at"] = 0.0


def classify_free_model(model, label="", description=""):
    """Suggest a Mintora token-equivalence tier for provider-free models.
    This is a review suggestion only; it does not create a USD price or enable billing.
    """
    text = " ".join(str(value or "") for value in (model, label, description)).casefold()
    tokens = set(text.replace("/", " ").replace(":", " ").replace("-", " ").replace("_", " ").split())
    high_terms = {"reasoning", "deepseek", "r1", "opus", "pro", "large", "70b", "72b", "405b"}
    low_terms = {"lite", "mini", "nano", "tiny", "small", "haiku", "1b", "3b"}
    if tokens.intersection(high_terms):
        tier, multiplier, units = "high", 1.5, 1_500_000
    elif tokens.intersection(low_terms):
        tier, multiplier, units = "low", 0.8, 800_000
    else:
        tier, multiplier, units = "medium", 1.0, 1_000_000
    return {
        "mintora_tier_suggestion": tier,
        "mintora_token_multiplier": multiplier,
        "mintora_units_per_provider_million": units,
        "classification_status": "suggested_pending_platform_review",
    }