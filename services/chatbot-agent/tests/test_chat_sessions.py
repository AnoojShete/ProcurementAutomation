"""Chat sessions belong to the person who started them: nobody else can add
to one, read it, list it or delete it; a malformed id or an oversized
question is refused before anything is stored or sent to the model."""
import asyncio
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api import chat
from app.schemas import MAX_MESSAGE_CHARS, ChatRequest
from shared.auth.middleware import CurrentUser

ALICE = CurrentUser(id=str(uuid.uuid4()), email="alice@example.com", role="requester")
BOB = CurrentUser(id=str(uuid.uuid4()), email="bob@example.com", role="requester")
NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _db_with(session):
    db = AsyncMock()
    db.add = MagicMock()
    db.get.return_value = session
    return db


def _alices_session():
    return SimpleNamespace(id=str(uuid.uuid4()), user_id=ALICE.id, title="hi", updated_at=None)


def test_owner_continues_her_own_chat():
    s = _alices_session()
    db = _db_with(s)
    got = run(chat._start_or_continue(db, ChatRequest(message="and then?", session_id=s.id), ALICE, NOW))
    assert got == s.id and s.updated_at == NOW
    db.add.assert_not_called()


def test_someone_elses_chat_is_refused_not_appended_to():
    s = _alices_session()
    db = _db_with(s)
    with pytest.raises(HTTPException) as e:
        run(chat._start_or_continue(db, ChatRequest(message="show me", session_id=s.id), BOB, NOW))
    assert e.value.status_code == 404
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_unknown_chat_gives_the_same_404():
    db = _db_with(None)
    with pytest.raises(HTTPException) as e:
        run(chat._start_or_continue(db, ChatRequest(message="x", session_id=str(uuid.uuid4())), ALICE, NOW))
    assert e.value.status_code == 404


def test_no_session_id_starts_a_new_chat_for_the_sender():
    db = _db_with(None)
    sid = run(chat._start_or_continue(db, ChatRequest(message="hello there"), ALICE, NOW))
    created = db.add.call_args.args[0]
    assert created.id == sid and created.user_id == ALICE.id and created.title == "hello there"


@pytest.mark.parametrize("bad", ["", "x" * (MAX_MESSAGE_CHARS + 1)])
def test_empty_or_oversized_question_refused(bad):
    with pytest.raises(ValidationError):
        ChatRequest(message=bad)


@pytest.mark.parametrize("bad", ["abc", "1' OR '1'='1", str(uuid.uuid4()) + "x"])
def test_malformed_session_id_refused(bad):
    with pytest.raises(ValidationError):
        ChatRequest(message="hi", session_id=bad)


def test_reading_or_deleting_someone_elses_chat_is_404():
    s = _alices_session()
    for call in (chat.get_session, chat.delete_session):
        db = _db_with(s)
        with pytest.raises(HTTPException) as e:
            run(call(uuid.UUID(s.id), BOB, db))
        assert e.value.status_code == 404
        db.delete.assert_not_called()


def test_owner_deletes_her_chat_and_its_messages():
    s = _alices_session()
    db = _db_with(s)
    run(chat.delete_session(uuid.UUID(s.id), ALICE, db))
    db.delete.assert_awaited_once_with(s)
    assert "chat_messages" in str(db.execute.call_args.args[0])
    db.commit.assert_awaited()


def test_list_is_filtered_to_the_caller():
    db = AsyncMock()
    db.execute.return_value = MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[]))))
    run(chat.list_sessions(ALICE, db))
    stmt = db.execute.call_args.args[0]
    assert "chat_sessions.user_id = " in str(stmt)
    assert stmt.compile().params["user_id_1"] == ALICE.id
