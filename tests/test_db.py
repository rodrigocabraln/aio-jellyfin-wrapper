from pathlib import Path

from aio_jellyfin_wrapper.db import Database


def test_tokens_revocation_state_and_restart(tmp_path: Path):
    db = Database(tmp_path, "alice")
    server_id, user_id = db.identity("server_id"), db.identity("user_id")
    token = db.issue_token("device", "TvClient")
    assert len(token) == 32 and token.isalnum()
    assert db.valid_token(token)
    db.revoke_token(token)
    assert not db.valid_token(token)
    persistent_token = db.issue_token("device-2", "Infuse")
    db.update_state("movie", position_ticks=123, favorite=True, stopped=True)
    db.close()

    reopened = Database(tmp_path, "alice")
    assert reopened.identity("server_id") == server_id
    assert reopened.identity("user_id") == user_id
    assert reopened.valid_token(persistent_token)
    assert reopened.state("movie")["PlaybackPositionTicks"] == 123
    assert reopened.state("movie")["IsFavorite"] is True
    assert reopened.resumable_ids() == ["movie"]
    tables = {row[0] for row in reopened.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "cache" not in tables
    assert "streams" not in tables
    assert "items" not in tables
    assert "item_refs" in tables
    reopened.close()


def test_identical_state_is_not_rewritten_and_updates_use_upsert(tmp_path: Path):
    db = Database(tmp_path, "alice")
    statements = []
    db.conn.set_trace_callback(statements.append)

    db.update_state("movie", position_ticks=123)
    first_writes = [sql for sql in statements if sql.lstrip().upper().startswith("INSERT INTO USER_STATE")]
    assert len(first_writes) == 1
    assert "ON CONFLICT" in first_writes[0].upper()

    statements.clear()
    db.update_state("movie", position_ticks=123)
    assert not [sql for sql in statements if sql.lstrip().upper().startswith("INSERT INTO USER_STATE")]
    db.close()
