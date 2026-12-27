import base64
import json
from urllib.parse import urlparse, parse_qs

import pytest

from gmail_api import GmailApiClient


class Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit):
        return self.payload


def test_list_messages_bounds_and_query():
    seen = []
    def opener(request, timeout):
        seen.append(request)
        return Response({"messages": [{"id": "m1"}]})
    client = GmailApiClient("short-token", opener=opener)
    result = client.list_messages(query="from:client@example.test", max_results=10)
    assert result["messages"][0]["id"] == "m1"
    assert parse_qs(urlparse(seen[0].full_url).query)["maxResults"] == ["10"]
    with pytest.raises(ValueError):
        client.list_messages(max_results=100)


def test_get_message_extracts_headers_and_plain_text():
    text = base64.urlsafe_b64encode(b"Hello from customer").decode().rstrip("=")
    def opener(_request, _timeout):
        return Response({
            "id": "m1", "threadId": "t1", "snippet": "Hello",
            "payload": {"headers": [
                {"name": "From", "value": "client@example.test"},
                {"name": "Subject", "value": "Question"},
                {"name": "Message-ID", "value": "<m1@example.test>"},
            ], "mimeType": "text/plain", "body": {"data": text}},
        })
    message = GmailApiClient("token", opener=opener).get_message("m1")
    assert message["from"] == "client@example.test"
    assert message["subject"] == "Question"
    assert message["body_text"] == "Hello from customer"
    with pytest.raises(ValueError):
        GmailApiClient("token", opener=opener).get_message("../bad")


def test_send_reply_builds_threaded_message_and_rejects_header_injection():
    seen = []
    def opener(request, _timeout):
        seen.append(request)
        return Response({"id": "sent1", "threadId": "thread1"})
    result = GmailApiClient("token", opener=opener).send_reply(
        thread_id="thread1", to="client@example.test", subject="Question",
        body="Thank you", in_reply_to="<m1@example.test>",
    )
    assert result["id"] == "sent1"
    payload = json.loads(seen[0].data)
    raw = base64.urlsafe_b64decode(payload["raw"] + "=" * (-len(payload["raw"]) % 4))
    assert b"In-Reply-To: <m1@example.test>" in raw
    with pytest.raises(ValueError):
        GmailApiClient("token", opener=opener).send_reply(
            thread_id="t", to="victim@example.test\r\nBcc:other@example.test",
            subject="s", body="b",
        )
