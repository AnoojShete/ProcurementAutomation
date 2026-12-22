import logging
import uuid
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete, select

from app.database import get_db
from app.models import ChatSession, ChatMessage
from app.schemas import ChatRequest, ChatResponse, ChatMessageOut, ChatSessionOut, ChatSessionDetail
from app.services.llm_client import query_llm_with_tools, stream_llm_with_tools
from shared.auth.middleware import get_current_user, CurrentUser

router = APIRouter()
logger = logging.getLogger(__name__)

# Past chats listed per person (newest first).
SESSION_LIST_LIMIT = 50
_NOT_FOUND = {"code": "chat_not_found", "message": "No such chat."}


async def _owned_session(db: AsyncSession, session_id: str, user: CurrentUser) -> ChatSession:
    """The chat, if it is this user's; otherwise 404 (the same answer as a
    chat that doesn't exist, so ids can't be probed)."""
    session = await db.get(ChatSession, session_id)
    if session is None or str(session.user_id) != str(user.id):
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return session


async def _start_or_continue(db: AsyncSession, body: ChatRequest, user: CurrentUser, now: datetime) -> str:
    """The session this message belongs to: a new one, or the user's own
    existing one (anyone else's is refused, never appended to)."""
    if not body.session_id:
        session_id = str(uuid.uuid4())
        db.add(ChatSession(id=session_id, user_id=user.id, title=body.message[:50], created_at=now, updated_at=now))
        await db.commit()
        return session_id
    session = await _owned_session(db, body.session_id, user)
    session.updated_at = now
    return session.id

@router.post("/", response_model=ChatResponse)
async def send_message(
    body: ChatRequest,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    now = datetime.now(timezone.utc)
    session_id = await _start_or_continue(db, body, user, now)

    user_msg = ChatMessage(id=str(uuid.uuid4()), session_id=session_id, role="user", content=body.message, created_at=now)
    db.add(user_msg)
    await db.commit()

    history_res = await db.execute(select(ChatMessage).where(ChatMessage.session_id == session_id).order_by(ChatMessage.created_at))
    history = list(history_res.scalars().all())[-10:]

    try:
        # The user object scopes both retrieval and tool calls to what this user may see.
        reply = await query_llm_with_tools(history, user, db)
    except Exception as e:
        logger.error(f"Assistant reply failed: {type(e).__name__}: {e}", exc_info=True)
        reply = "Sorry, I am having trouble connecting to my AI brain."

    assistant_msg = ChatMessage(id=str(uuid.uuid4()), session_id=session_id, role="assistant", content=reply, created_at=datetime.now(timezone.utc))
    db.add(assistant_msg)
    await db.commit()

    out_history = [ChatMessageOut(role=m.role, content=m.content) for m in history]
    out_history.append(ChatMessageOut(role="assistant", content=reply))

    return ChatResponse(session_id=session_id, message=reply, history=out_history)


@router.post("/stream")
async def send_message_stream(
    body: ChatRequest,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Stream the assistant reply token-by-token as Server-Sent Events.

    The final SSE event contains ``{"done": true, "full_reply": "..."}`` and a
    ``session_id`` field so the client can track the conversation.  The assistant
    message is persisted to the database *after* the stream completes.
    """
    import json as _json

    now = datetime.now(timezone.utc)
    session_id = await _start_or_continue(db, body, user, now)

    user_msg = ChatMessage(id=str(uuid.uuid4()), session_id=session_id, role="user", content=body.message, created_at=now)
    db.add(user_msg)
    await db.commit()

    history_res = await db.execute(select(ChatMessage).where(ChatMessage.session_id == session_id).order_by(ChatMessage.created_at))
    history = list(history_res.scalars().all())[-10:]

    async def event_generator():
        full_reply = ""
        try:
            async for sse_chunk in stream_llm_with_tools(history, user, db):
                # Parse the SSE data line to accumulate the full reply
                if sse_chunk.startswith("data: "):
                    try:
                        payload = _json.loads(sse_chunk[6:].strip())
                        if payload.get("done"):
                            full_reply = payload.get("full_reply", full_reply)
                            # Inject session_id into the final event
                            payload["session_id"] = session_id
                            yield f"data: {_json.dumps(payload)}\n\n"
                            continue
                    except _json.JSONDecodeError:
                        pass
                yield sse_chunk
        except Exception as e:
            logger.error(f"Stream failed: {type(e).__name__}: {e}", exc_info=True)
            full_reply = full_reply or "Sorry, I am having trouble connecting to my AI brain."
            yield f"data: {_json.dumps({'token': full_reply})}\n\n"
            yield f"data: {_json.dumps({'done': True, 'full_reply': full_reply, 'session_id': session_id})}\n\n"
        finally:
            # Persist the assistant message after the stream finishes
            if full_reply:
                assistant_msg = ChatMessage(
                    id=str(uuid.uuid4()), session_id=session_id,
                    role="assistant", content=full_reply,
                    created_at=datetime.now(timezone.utc))
                db.add(assistant_msg)
                await db.commit()

    return StreamingResponse(event_generator(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})



@router.get("/sessions", response_model=list[ChatSessionOut])
async def list_sessions(user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """This user's past chats, newest first (only their own)."""
    rows = (await db.execute(
        select(ChatSession).where(ChatSession.user_id == user.id)
        .order_by(ChatSession.updated_at.desc().nullslast()).limit(SESSION_LIST_LIMIT)
    )).scalars().all()
    return [ChatSessionOut(id=str(r.id), title=r.title, updated_at=r.updated_at) for r in rows]


@router.get("/sessions/{session_id}", response_model=ChatSessionDetail)
async def get_session(session_id: uuid.UUID, user: CurrentUser = Depends(get_current_user),
                      db: AsyncSession = Depends(get_db)):
    """One of this user's chats with its questions and answers."""
    session = await _owned_session(db, str(session_id), user)
    msgs = (await db.execute(
        select(ChatMessage).where(ChatMessage.session_id == session.id, ChatMessage.role.in_(["user", "assistant"]))
        .order_by(ChatMessage.created_at)
    )).scalars().all()
    return ChatSessionDetail(id=str(session.id), title=session.title, updated_at=session.updated_at,
                             messages=[ChatMessageOut(role=m.role, content=m.content) for m in msgs])


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(session_id: uuid.UUID, user: CurrentUser = Depends(get_current_user),
                         db: AsyncSession = Depends(get_db)):
    """Delete one of this user's chats and every message in it."""
    session = await _owned_session(db, str(session_id), user)
    await db.execute(delete(ChatMessage).where(ChatMessage.session_id == session.id))
    await db.delete(session)
    await db.commit()
