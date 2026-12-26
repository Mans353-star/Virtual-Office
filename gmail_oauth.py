"""Google OAuth 2.0 Authorization Code + PKCE helpers for Gmail.

No credentials or tokens are logged. The caller is responsible for session-bound
state, user authorization, and storing encrypted refresh tokens.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from cryptography.fernet import Fernet, InvalidToken

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
REVOKE_ENDPOINT = "https://oauth2.googleapis.com/revoke"
USERINFO_ENDPOINT = "https://openidconnect.googleapis.com/v1/userinfo"
GMAIL_SCOPES = (
    "openid",
    "email",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/drive.file",
)


def new_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    return verifier, challenge


def authorization_url(*, client_id: str, redirect_uri: str, state: str, code_challenge: str) -> str:
    if not all(isinstance(value, str) and value for value in (client_id, redirect_uri, state, code_challenge)):
        raise ValueError("Google OAuth client, redirect URI, state and PKCE challenge are required")
    query = urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(GMAIL_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    })
    return f"{AUTH_ENDPOINT}?{query}"


def _json_request(url: str, *, data: dict | None = None, access_token: str | None = None, opener=None) -> dict:
    body = urlencode(data).encode("utf-8") if data is not None else None
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    request = Request(url, data=body, headers=headers, method="POST" if body is not None else "GET")
    open_url = opener or urlopen
    with open_url(request, timeout=15) as response:
        payload = response.read(1024 * 1024 + 1)
    if len(payload) > 1024 * 1024:
        raise ValueError("Google OAuth response is too large")
    result = json.loads(payload.decode("utf-8"))
    if not isinstance(result, dict):
        raise ValueError("Invalid Google OAuth response")
    return result


def exchange_authorization_code(
    *, code: str, verifier: str, client_id: str, client_secret: str,
    redirect_uri: str, opener=None,
) -> dict:
    if not all(isinstance(value, str) and value for value in (code, verifier, client_id, client_secret, redirect_uri)):
        raise ValueError("Google OAuth authorization parameters are incomplete")
    result = _json_request(TOKEN_ENDPOINT, data={
        "code": code,
        "code_verifier": verifier,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }, opener=opener)
    if not isinstance(result.get("access_token"), str) or not result["access_token"]:
        raise PermissionError("Google did not return an access token")
    return result


def refresh_access_token(
    *, refresh_token: str, client_id: str, client_secret: str, opener=None,
) -> dict:
    if not all(isinstance(value, str) and value for value in (refresh_token, client_id, client_secret)):
        raise ValueError("Google OAuth refresh parameters are incomplete")
    result = _json_request(TOKEN_ENDPOINT, data={
        "refresh_token": refresh_token,
        "client_id": client_id,
        "client_secret": client_secret,
        "grant_type": "refresh_token",
    }, opener=opener)
    if not isinstance(result.get("access_token"), str) or not result["access_token"]:
        raise PermissionError("Google did not return a refreshed access token")
    return result


def fetch_google_identity(access_token: str, *, opener=None) -> dict:
    result = _json_request(USERINFO_ENDPOINT, access_token=access_token, opener=opener)
    if not isinstance(result.get("sub"), str) or not result["sub"]:
        raise PermissionError("Google identity response omitted subject")
    email = result.get("email")
    if not isinstance(email, str) or not email or result.get("email_verified") is not True:
        raise PermissionError("Google account email is not verified")
    return {"sub": result["sub"], "email": email.lower()}


def encrypt_refresh_token(token: str, key: str | None = None) -> bytes:
    raw_key = key or os.environ.get("MINTORA_GMAIL_TOKEN_ENCRYPTION_KEY", "")
    if not isinstance(token, str) or not token or not raw_key:
        raise ValueError("A refresh token and Gmail encryption key are required")
    try:
        return Fernet(raw_key.encode("ascii")).encrypt(token.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise ValueError("MINTORA_GMAIL_TOKEN_ENCRYPTION_KEY is invalid") from exc


def decrypt_refresh_token(ciphertext: bytes, key: str | None = None) -> str:
    raw_key = key or os.environ.get("MINTORA_GMAIL_TOKEN_ENCRYPTION_KEY", "")
    if not raw_key:
        raise ValueError("Gmail token encryption key is not configured")
    try:
        return Fernet(raw_key.encode("ascii")).decrypt(bytes(ciphertext)).decode("utf-8")
    except (InvalidToken, ValueError, TypeError, UnicodeDecodeError) as exc:
        raise PermissionError("Gmail refresh token could not be decrypted") from exc



def revoke_google_token(token: str, *, opener=None) -> bool:
    if not isinstance(token, str) or not token:
        raise ValueError("A Google token is required for revocation")
    _json_request(REVOKE_ENDPOINT, data={"token": token}, opener=opener)
    return True
