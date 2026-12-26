import sqlite3

import pytest

from gmail_account_access import (
    activate_connection, can_access_connection, get_active_connection,
    get_connection_ciphertext, grant_connection_access, init_gmail_access_schema,
    is_quick_reply_allowed, list_quick_reply_allowlist, list_visible_connections,
    register_connection, revoke_connection, revoke_connection_access,
    set_quick_reply_allowed, set_visibility,
)


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    init_gmail_access_schema(connection)
    yield connection
    connection.close()


def add(conn, owner="owner", email="private@example.com"):
    return register_connection(
        conn, owner_user_id=owner, provider_subject="subject-" + email,
        email=email, refresh_token_ciphertext=b"encrypted-token-bytes",
        scopes=["https://www.googleapis.com/auth/gmail.readonly"],
    )


def test_new_connection_is_private_and_only_owner_sees_it(conn):
    connection_id = add(conn)
    assert [x["email"] for x in list_visible_connections(conn, "owner")] == ["private@example.com"]
    assert list_visible_connections(conn, "member") == []
    assert not can_access_connection(conn, connection_id, "member")


def test_shared_account_requires_explicit_user_grant(conn):
    connection_id = add(conn)
    assert set_visibility(conn, connection_id=connection_id, actor_user_id="owner", visibility="shared")
    assert list_visible_connections(conn, "member") == []
    assert grant_connection_access(
        conn, connection_id=connection_id, actor_user_id="owner", target_user_id="member"
    )
    assert [x["email"] for x in list_visible_connections(conn, "member")] == ["private@example.com"]


def test_private_toggle_hides_account_even_after_old_grant(conn):
    connection_id = add(conn)
    set_visibility(conn, connection_id=connection_id, actor_user_id="owner", visibility="shared")
    grant_connection_access(conn, connection_id=connection_id, actor_user_id="owner", target_user_id="member")
    assert list_visible_connections(conn, "member")
    assert set_visibility(conn, connection_id=connection_id, actor_user_id="owner", visibility="private")
    assert list_visible_connections(conn, "member") == []
    assert not can_access_connection(conn, connection_id, "member")


def test_switch_checks_acl_and_active_account_is_revalidated(conn):
    first = add(conn, email="one@example.com")
    second = add(conn, email="two@example.com")
    state = {}
    assert activate_connection(conn, connection_id=first, user_id="owner", session_state=state)
    assert get_active_connection(conn, user_id="owner", session_state=state)["email"] == "one@example.com"
    assert activate_connection(conn, connection_id=second, user_id="owner", session_state=state)
    assert get_active_connection(conn, user_id="owner", session_state=state)["email"] == "two@example.com"
    assert activate_connection(conn, connection_id=first, user_id="stranger", session_state={}) is None


def test_non_owner_cannot_change_visibility_or_revoke(conn):
    connection_id = add(conn)
    assert not set_visibility(conn, connection_id=connection_id, actor_user_id="member", visibility="shared")
    assert not revoke_connection(conn, connection_id=connection_id, actor_user_id="member")
    with pytest.raises(ValueError):
        set_visibility(conn, connection_id=connection_id, actor_user_id="owner", visibility="all")


def test_revocation_invalidates_existing_session_selection(conn):
    connection_id = add(conn)
    state = {}
    activate_connection(conn, connection_id=connection_id, user_id="owner", session_state=state)
    assert revoke_connection(conn, connection_id=connection_id, actor_user_id="owner")
    assert get_active_connection(conn, user_id="owner", session_state=state) is None
    assert "active_gmail_connection_id" not in state
    row = conn.execute(
        "SELECT refresh_token_ciphertext FROM gmail_connections WHERE id=?", (connection_id,)
    ).fetchone()
    assert bytes(row["refresh_token_ciphertext"]) == b""


def test_access_revocation_is_immediate(conn):
    connection_id = add(conn)
    set_visibility(conn, connection_id=connection_id, actor_user_id="owner", visibility="shared")
    grant_connection_access(conn, connection_id=connection_id, actor_user_id="owner", target_user_id="member")
    assert revoke_connection_access(
        conn, connection_id=connection_id, actor_user_id="owner", target_user_id="member"
    )
    assert list_visible_connections(conn, "member") == []


def test_plaintext_token_not_accepted(conn):
    with pytest.raises(ValueError):
        register_connection(
            conn, owner_user_id="owner", provider_subject="subject-3",
            email="x@example.com", refresh_token_ciphertext="plaintext",
            scopes=["gmail.readonly"],
        )



def test_quick_reply_allowlist_is_owner_managed_and_does_not_block_manual_addresses(conn):
    connection_id = add(conn)
    assert set_quick_reply_allowed(
        conn, connection_id=connection_id, owner_user_id="owner",
        email="Client@Example.com", allowed=True,
    )
    assert list_quick_reply_allowlist(
        conn, connection_id=connection_id, owner_user_id="owner"
    ) == ["client@example.com"]
    assert is_quick_reply_allowed(conn, connection_id=connection_id, email="CLIENT@example.com")
    assert not is_quick_reply_allowed(conn, connection_id=connection_id, email="other@example.com")
    assert not set_quick_reply_allowed(
        conn, connection_id=connection_id, owner_user_id="member",
        email="other@example.com", allowed=True,
    )
    assert set_quick_reply_allowed(
        conn, connection_id=connection_id, owner_user_id="owner",
        email="client@example.com", allowed=False,
    )
    assert not is_quick_reply_allowed(conn, connection_id=connection_id, email="client@example.com")


def test_encrypted_refresh_token_is_only_retrieved_after_access_check(conn):
    connection_id = add(conn)
    assert get_connection_ciphertext(
        conn, connection_id=connection_id, user_id="owner"
    ) == b"encrypted-token-bytes"
    assert get_connection_ciphertext(
        conn, connection_id=connection_id, user_id="member"
    ) is None
