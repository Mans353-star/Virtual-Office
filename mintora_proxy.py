"""Explicit, bounded trust configuration for a single reverse-proxy deployment hop."""
from __future__ import annotations

import os

from werkzeug.middleware.proxy_fix import ProxyFix


def configure_trusted_proxy(app, environ=None) -> int:
    """Trust only the explicitly configured number of proxies (zero by default)."""
    values = os.environ if environ is None else environ
    raw = str(values.get("MINTORA_TRUSTED_PROXY_HOPS", "0")).strip()
    try:
        hops = int(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("MINTORA_TRUSTED_PROXY_HOPS must be 0 or 1") from exc
    if hops not in (0, 1):
        raise RuntimeError("MINTORA_TRUSTED_PROXY_HOPS must be 0 or 1")
    app.config["MINTORA_TRUSTED_PROXY_HOPS"] = hops
    if hops:
        app.wsgi_app = ProxyFix(
            app.wsgi_app,
            x_for=hops,
            x_proto=hops,
            x_host=hops,
            x_port=hops,
            x_prefix=0,
        )
    return hops
