"""HTTP smoke tests for the Flask web application."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as mintora_app  # noqa: E402


def test_homepage_serves_web_interface():
    response = mintora_app.app.test_client().get("/")
    assert response.status_code == 200
    assert b"<!doctype html>" in response.data.lower()


def test_models_api_returns_json():
    response = mintora_app.app.test_client().get("/api/models")
    assert response.status_code == 200
    payload = response.get_json()
    assert isinstance(payload, dict)
    assert "models" in payload
