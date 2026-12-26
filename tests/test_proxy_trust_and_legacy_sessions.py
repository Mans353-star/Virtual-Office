from flask import Flask, jsonify, session

import pytest

import app as mintora_app
from mintora_proxy import configure_trusted_proxy


def test_legacy_session_without_platform_admin_identity_fails_closed():
    client = mintora_app.app.test_client()
    with client.session_transaction() as state:
        state["mintora_authenticated"] = True
        state["tenant_id"] = "legacy"
        state["tenant_role"] = "superadmin"
        state["mintora_csrf"] = "test-csrf"

    status = client.get("/api/auth/session")
    assert status.status_code == 200
    assert status.get_json()["authenticated"] is False
    assert status.get_json()["role"] is None

    private = client.get("/api/tasks")
    assert private.status_code == 401
    assert private.get_json()["code"] == "platform_admin_inactive"


def test_legacy_session_with_wrong_role_fails_closed():
    client = mintora_app.app.test_client()
    with client.session_transaction() as state:
        state["mintora_authenticated"] = True
        state["tenant_id"] = "legacy"
        state["tenant_role"] = "owner"
        state["platform_admin_id"] = "not-a-platform-admin"
        state["platform_admin_token_version"] = 0

    response = client.get("/api/tasks")
    assert response.status_code == 401


def _proxy_app(hops):
    application = Flask(__name__)
    configure_trusted_proxy(application, {"MINTORA_TRUSTED_PROXY_HOPS": str(hops)})

    @application.get("/identity")
    def identity():
        from flask import request
        return jsonify(remote_addr=request.remote_addr, scheme=request.scheme, host=request.host)

    return application


def test_proxyfix_trusts_exactly_one_configured_proxy_hop():
    client = _proxy_app(1).test_client()
    response = client.get(
        "/identity",
        environ_overrides={
            "REMOTE_ADDR": "10.0.0.10",
            "HTTP_X_FORWARDED_FOR": "198.51.100.24",
            "HTTP_X_FORWARDED_PROTO": "https",
            "HTTP_X_FORWARDED_HOST": "mintora.example.test",
            "HTTP_X_FORWARDED_PORT": "443",
        },
    )
    assert response.get_json() == {
        "remote_addr": "198.51.100.24",
        "scheme": "https",
        "host": "mintora.example.test",
    }


def test_proxy_headers_are_not_trusted_by_default():
    client = _proxy_app(0).test_client()
    response = client.get(
        "/identity",
        environ_overrides={
            "REMOTE_ADDR": "10.0.0.10",
            "HTTP_X_FORWARDED_FOR": "198.51.100.24",
            "HTTP_X_FORWARDED_PROTO": "https",
            "HTTP_X_FORWARDED_HOST": "attacker.example",
        },
    )
    assert response.get_json()["remote_addr"] == "10.0.0.10"
    assert response.get_json()["scheme"] == "http"


@pytest.mark.parametrize("value", ["-1", "2", "abc", ""])
def test_proxy_hop_configuration_rejects_unsafe_values(value):
    with pytest.raises(RuntimeError):
        configure_trusted_proxy(Flask(__name__), {"MINTORA_TRUSTED_PROXY_HOPS": value})
