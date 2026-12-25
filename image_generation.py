"""Safe text-to-image adapters for Gemini and OpenRouter.

Only models with a verified image-output endpoint and a discoverable per-image
price are exposed. Provider credentials are never returned or logged.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

OPENROUTER_BASE = "https://openrouter.ai/api/v1"
GEMINI_IMAGE_MODEL = "gemini-3.1-flash-image"
_GEMINI_INPUT_PER_M = Decimal("0.50")
_GEMINI_OUTPUT_PER_M = Decimal("60")
_GEMINI_IMAGE_OUTPUT_TOKENS_1K = 1120
_CACHE_LOCK = threading.Lock()
_CACHE = {"expires": 0.0, "models": None}


def _request_json(url, *, method="GET", headers=None, payload=None, timeout=20, opener=None, max_bytes=8 * 1024 * 1024):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(url, data=body, headers=headers or {}, method=method)
    try:
        with (opener or urlopen)(request, timeout=timeout) as response:
            raw = response.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("Image provider response exceeded the safety limit.")
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Unexpected image provider response.")
        return value
    except HTTPError as exc:
        # Do not surface provider response bodies; they may contain request metadata.
        raise RuntimeError(f"Image provider returned HTTP {exc.code}.") from exc
    except (OSError, URLError, TimeoutError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Image provider is temporarily unavailable.") from exc


def _image_endpoint_price(endpoint_payload):
    endpoints = endpoint_payload.get("endpoints") if isinstance(endpoint_payload, dict) else None
    prices = []
    if not isinstance(endpoints, list):
        return None
    for endpoint in endpoints:
        if not isinstance(endpoint, dict):
            continue
        for line in endpoint.get("pricing") or []:
            if not isinstance(line, dict) or line.get("billable") != "output_image":
                continue
            if line.get("unit") != "image":
                continue
            try:
                price = Decimal(str(line.get("cost_usd")))
            except (InvalidOperation, TypeError, ValueError):
                continue
            if price.is_finite() and price >= 0:
                prices.append(price)
    return min(prices) if prices else None


def fetch_image_models(*, force_refresh=False, opener=None, now=None):
    """Return Gemini and OpenRouter image models with verified price metadata."""
    current = time.time() if now is None else float(now)
    with _CACHE_LOCK:
        if not force_refresh and _CACHE["models"] is not None and current < _CACHE["expires"]:
            return [dict(item) for item in _CACHE["models"]]

    rows = [{
        "provider": "gemini",
        "model": GEMINI_IMAGE_MODEL,
        "label": "Gemini 3.1 Flash Image (Nano Banana 2)",
        "estimated_cost_usd": str(
            (_GEMINI_IMAGE_OUTPUT_TOKENS_1K * _GEMINI_OUTPUT_PER_M / Decimal("1000000"))
            .quantize(Decimal("0.00000001"))
        ),
        "estimated_cost_usd_by_resolution": {
            "1K": "0.06720000", "2K": "0.10080000", "4K": "0.15120000",
        },
        "free": False,
        "supports_aspect_ratio": True,
        "aspect_ratios": ["1:1", "16:9", "9:16", "4:3", "3:4"],
        "resolutions": ["1K", "2K", "4K"],
        "pricing_source": "Google published token pricing; 1K output estimate",
    }]

    try:
        catalog = _request_json(
            OPENROUTER_BASE + "/images/models",
            headers={"Accept": "application/json", "User-Agent": "Mintora-Image-Catalog/1.0"},
            opener=opener,
        )
    except RuntimeError:
        with _CACHE_LOCK:
            _CACHE["models"] = rows
            _CACHE["expires"] = current + 60
        return [dict(item) for item in rows]
    models = catalog.get("data")
    if not isinstance(models, list):
        raise RuntimeError("OpenRouter image catalog response was invalid.")
    for item in models[:100]:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        endpoint_path = str(item.get("endpoints") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,200}", model_id):
            continue
        if endpoint_path.startswith("/api/v1/"):
            endpoint_url = "https://openrouter.ai" + endpoint_path
        elif endpoint_path.startswith("/"):
            endpoint_url = OPENROUTER_BASE + endpoint_path
        else:
            endpoint_url = endpoint_path
        parsed = urlparse(endpoint_url)
        if parsed.scheme != "https" or parsed.netloc != "openrouter.ai" or not parsed.path.startswith("/api/v1/images/models/"):
            continue
        try:
            endpoint_data = _request_json(
                endpoint_url,
                headers={"Accept": "application/json", "User-Agent": "Mintora-Image-Catalog/1.0"},
                opener=opener,
            )
        except RuntimeError:
            continue
        price = _image_endpoint_price(endpoint_data)
        if price is None:
            continue
        supported = item.get("supported_parameters") or {}
        all_resolution_values = (supported.get("resolution") or {}).get("values") or []
        if all_resolution_values and "1K" not in all_resolution_values:
            continue
        resolution_values = ["1K"] if "1K" in all_resolution_values else []
        supports_aspect_ratio = "aspect_ratio" in supported
        aspect_ratio_values = (supported.get("aspect_ratio") or {}).get("values") or []
        rows.append({
            "provider": "openrouter",
            "model": model_id,
            "label": str(item.get("name") or model_id)[:240],
            "estimated_cost_usd": str(price.quantize(Decimal("0.00000001"))),
            "free": model_id.endswith(":free") and price == 0,
            "supports_aspect_ratio": supports_aspect_ratio,
            "aspect_ratios": list(aspect_ratio_values),
            "resolutions": list(resolution_values),
            "pricing_source": "OpenRouter live per-endpoint output-image price",
        })
    rows.sort(key=lambda x: (x["provider"] != "openrouter", Decimal(x["estimated_cost_usd"]), x["label"].casefold()))
    with _CACHE_LOCK:
        _CACHE["models"] = rows
        _CACHE["expires"] = current + 300
    return [dict(item) for item in rows]


def generate_openrouter_image(model, prompt, *, resolution="1K", aspect_ratio="1:1", supports_resolution=True, supports_aspect_ratio=True, opener=None):
    import os
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise RuntimeError("مفتاح OPENROUTER_API_KEY غير مضبوط.")
    payload = {
        "model": model,
        "prompt": prompt,
        "n": 1,
        "response_format": "b64_json",
        "provider": {"sort": "price"},
    }
    if supports_resolution:
        payload["resolution"] = resolution
    if supports_aspect_ratio:
        payload["aspect_ratio"] = aspect_ratio
    result = _request_json(
        OPENROUTER_BASE + "/images",
        method="POST",
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mintora-Image-Generation/1.0",
        },
        payload=payload,
        timeout=180,
        opener=opener,
        max_bytes=32 * 1024 * 1024,
    )
    data = result.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise RuntimeError("OpenRouter did not return an image.")
    encoded = data[0].get("b64_json")
    if not isinstance(encoded, str) or len(encoded) > 40_000_000:
        raise RuntimeError("OpenRouter image payload was missing or too large.")
    try:
        image_bytes = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError) as exc:
        raise RuntimeError("OpenRouter returned an invalid image payload.") from exc
    media_type = str(data[0].get("media_type") or "image/png").lower()
    if media_type not in ("image/png", "image/jpeg", "image/webp"):
        raise RuntimeError("OpenRouter returned an unsupported image format.")
    cost = (result.get("usage") or {}).get("cost")
    if cost is None:
        raise RuntimeError("OpenRouter did not report the completed image cost; wallet settlement was held for review.")
    try:
        cost = Decimal(str(cost))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RuntimeError("OpenRouter returned an invalid image cost.") from exc
    if not cost.is_finite() or cost < 0:
        raise RuntimeError("OpenRouter returned an invalid image cost.")
    usage = result.get("usage") or {}
    input_tokens = int(usage.get("prompt_tokens") or 0)
    output_tokens = int(usage.get("completion_tokens") or 0)
    return image_bytes, media_type, cost, str(result.get("id") or ""), input_tokens, output_tokens


def generate_gemini_image(prompt, *, resolution="1K", aspect_ratio="1:1", opener=None):
    import os
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("مفتاح GEMINI_API_KEY غير مضبوط.")
    payload = {
        "model": GEMINI_IMAGE_MODEL,
        "input": prompt,
        "response_format": {
            "type": "image",
            "aspect_ratio": aspect_ratio,
            "image_size": resolution,
        },
    }
    result = _request_json(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        method="POST",
        headers={
            "x-goog-api-key": key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        payload=payload,
        timeout=180,
        opener=opener,
        max_bytes=32 * 1024 * 1024,
    )
    image_part = result.get("output_image") or {}
    if not image_part:
        for step in result.get("steps") or []:
            if not isinstance(step, dict) or step.get("type") != "model_output":
                continue
            image_part = next(
                (part for part in (step.get("content") or [])
                 if isinstance(part, dict) and part.get("type") == "image"),
                {},
            )
            if image_part:
                break
    if not isinstance(image_part, dict):
        raise RuntimeError("Gemini did not return an image.")
    encoded = image_part.get("data")
    if not isinstance(encoded, str) or len(encoded) > 40_000_000:
        raise RuntimeError("Gemini image payload was missing or too large.")
    try:
        image_bytes = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError) as exc:
        raise RuntimeError("Gemini returned an invalid image payload.") from exc
    media_type = str(image_part.get("mime_type") or image_part.get("mimeType") or "image/png").lower()
    if media_type not in ("image/png", "image/jpeg", "image/webp"):
        raise RuntimeError("Gemini returned an unsupported image format.")
    usage = result.get("usage") or result.get("usageMetadata") or result.get("usage_metadata") or {}
    input_tokens = int(usage.get("input_tokens") or usage.get("prompt_tokens") or usage.get("promptTokenCount") or max(1, len(prompt) // 4))
    output_tokens = int(usage.get("output_tokens") or usage.get("candidatesTokenCount") or usage.get("candidates_token_count") or {
        "1K": 1120, "2K": 1680, "4K": 2520,
    }.get(resolution, _GEMINI_IMAGE_OUTPUT_TOKENS_1K))
    cost = (
        Decimal(input_tokens) * _GEMINI_INPUT_PER_M
        + Decimal(output_tokens) * _GEMINI_OUTPUT_PER_M
    ) / Decimal("1000000")
    return image_bytes, media_type, cost, str(result.get("id") or ""), input_tokens, output_tokens
