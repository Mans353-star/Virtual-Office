"""Minimal Gmail API client for inbox reads and explicit reply sends."""
from __future__ import annotations

import base64
import json
from email.message import EmailMessage
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

API_ROOT = "https://gmail.googleapis.com/gmail/v1/users/me"


def _request(path: str, *, access_token: str, method: str = "GET", payload: dict | None = None, opener=None) -> dict:
    if not isinstance(access_token, str) or not access_token:
        raise PermissionError("A short-lived Gmail access token is required")
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError("Gmail API path must be relative")
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = Request(API_ROOT + path, data=data, headers=headers, method=method)
    with (opener or urlopen)(request, timeout=20) as response:
        raw = response.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("Gmail API response is too large")
    result = json.loads(raw.decode("utf-8")) if raw else {}
    if not isinstance(result, dict):
        raise ValueError("Invalid Gmail API response")
    return result


def _decode_header(value: str) -> str:
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode("utf-8", errors="replace")
    except (ValueError, TypeError):
        return ""


def _headers(payload: dict) -> dict[str, str]:
    result = {}
    for item in payload.get("headers", []) if isinstance(payload, dict) else []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            result[item["name"].lower()] = str(item.get("value") or "")
    return result


def _body_text(payload: dict) -> str:
    if not isinstance(payload, dict):
        return ""
    body = payload.get("body") or {}
    if isinstance(body, dict) and body.get("data"):
        return _decode_header(body["data"])
    for part in payload.get("parts", []) if isinstance(payload.get("parts"), list) else []:
        if part.get("mimeType") == "text/plain":
            text = _body_text(part)
            if text:
                return text
    return ""


class GmailApiClient:
    def __init__(self, access_token: str, *, opener=None):
        self.access_token = access_token
        self.opener = opener

    def list_messages(self, *, query: str = "", max_results: int = 20, page_token: str | None = None) -> dict:
        if not isinstance(max_results, int) or not 1 <= max_results <= 50:
            raise ValueError("max_results must be between 1 and 50")
        params = {"maxResults": max_results}
        if query:
            params["q"] = str(query)[:500]
        if page_token:
            params["pageToken"] = str(page_token)[:2000]
        return _request("/messages?" + urlencode(params), access_token=self.access_token, opener=self.opener)

    def get_message(self, message_id: str, *, include_body: bool = True) -> dict:
        if not isinstance(message_id, str) or not message_id or len(message_id) > 200 or not message_id.replace("-", "").replace("_", "").isalnum():
            raise ValueError("Invalid Gmail message ID")
        fmt = "full" if include_body else "metadata"
        raw = _request("/messages/" + quote(message_id, safe="") + "?format=" + fmt +
                       ("&metadataHeaders=From&metadataHeaders=To&metadataHeaders=Subject&metadataHeaders=Date&metadataHeaders=Message-ID&metadataHeaders=References" if not include_body else ""),
                       access_token=self.access_token, opener=self.opener)
        payload = raw.get("payload") or {}
        headers = _headers(payload)
        return {
            "id": raw.get("id"),
            "thread_id": raw.get("threadId"),
            "from": headers.get("from", ""),
            "to": headers.get("to", ""),
            "subject": headers.get("subject", ""),
            "date": headers.get("date", ""),
            "message_id_header": headers.get("message-id", ""),
            "references": headers.get("references", ""),
            "snippet": raw.get("snippet", ""),
            "body_text": _body_text(payload)[:50000] if include_body else "",
        }

    def send_reply(
        self, *, thread_id: str, to: str, subject: str, body: str,
        in_reply_to: str = "", references: str = "",
    ) -> dict:
        if not isinstance(thread_id, str) or not thread_id or len(thread_id) > 200:
            raise ValueError("Invalid Gmail thread ID")
        if not isinstance(to, str) or len(to) > 320 or "@" not in to or any(ch in to for ch in "\r\n"):
            raise ValueError("Invalid reply recipient")
        if not isinstance(subject, str) or len(subject) > 998 or any(ch in subject for ch in "\r\n"):
            raise ValueError("Invalid reply subject")
        if not isinstance(body, str) or not body.strip() or len(body) > 50000:
            raise ValueError("Reply body is empty or too large")
        message = EmailMessage()
        message["To"] = to
        message["Subject"] = subject if subject.lower().startswith("re:") else "Re: " + subject
        if in_reply_to and len(in_reply_to) <= 998 and "\r" not in in_reply_to and "\n" not in in_reply_to:
            message["In-Reply-To"] = in_reply_to
        if references and len(references) <= 4000 and "\r" not in references and "\n" not in references:
            message["References"] = references
        message.set_content(body)
        encoded = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii").rstrip("=")
        return _request("/messages/send", access_token=self.access_token, method="POST",
                        payload={"raw": encoded, "threadId": thread_id}, opener=self.opener)
