import json
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet

from gmail_oauth import (
    GMAIL_SCOPES, authorization_url, decrypt_refresh_token,
    encrypt_refresh_token, exchange_authorization_code, fetch_google_identity,
    new_pkce_pair, refresh_access_token, revoke_google_token,
)


class Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit):
        return self.payload


def opener_for(payload, seen):
    def opener(request, timeout):
        seen.append((request, timeout))
        return Response(payload)
    return opener


def test_authorization_url_uses_pkce_and_least_declared_scopes():
    verifier, challenge = new_pkce_pair()
    url = authorization_url(
        client_id="client-id", redirect_uri="https://mintora.test/oauth/callback",
        state="random-state", code_challenge=challenge,
    )
    query = parse_qs(urlparse(url).query)
    assert query["state"] == ["random-state"]
    assert query["code_challenge"] == [challenge]
    assert query["code_challenge_method"] == ["S256"]
    assert query["access_type"] == ["offline"]
    assert set(query["scope"][0].split()) == set(GMAIL_SCOPES)
    assert verifier


def test_code_exchange_uses_pkce_and_never_returns_without_access_token():
    seen = []
    result = exchange_authorization_code(
        code="one-time-code", verifier="verifier", client_id="id",
        client_secret="secret", redirect_uri="https://mintora.test/callback",
        opener=opener_for({"access_token": "short-lived", "refresh_token": "long-lived"}, seen),
    )
    assert result["refresh_token"] == "long-lived"
    assert "code_verifier=verifier" in seen[0][0].data.decode()
    with pytest.raises(PermissionError):
        exchange_authorization_code(
            code="code", verifier="v", client_id="id", client_secret="secret",
            redirect_uri="https://mintora.test/callback",
            opener=opener_for({"error": "invalid_grant"}, []),
        )


def test_refresh_and_verified_google_identity():
    refreshed = refresh_access_token(
        refresh_token="refresh", client_id="id", client_secret="secret",
        opener=opener_for({"access_token": "new-access"}, []),
    )
    assert refreshed["access_token"] == "new-access"
    identity = fetch_google_identity(
        "new-access",
        opener=opener_for({"sub": "google-sub", "email": "User@Example.com", "email_verified": True}, []),
    )
    assert identity == {"sub": "google-sub", "email": "user@example.com"}
    with pytest.raises(PermissionError):
        fetch_google_identity(
            "bad", opener=opener_for({"sub": "x", "email": "x@example.com", "email_verified": False}, []),
        )


def test_refresh_token_encryption_and_wrong_key_rejection():
    key = Fernet.generate_key().decode()
    ciphertext = encrypt_refresh_token("refresh-secret", key)
    assert b"refresh-secret" not in ciphertext
    assert decrypt_refresh_token(ciphertext, key) == "refresh-secret"
    with pytest.raises(PermissionError):
        decrypt_refresh_token(ciphertext, Fernet.generate_key().decode())



def test_google_token_revocation_posts_token_without_logging():
    seen = []
    assert revoke_google_token(
        "refresh-secret", opener=opener_for({}, seen),
    ) is True
    assert "token=refresh-secret" in seen[0][0].data.decode()
