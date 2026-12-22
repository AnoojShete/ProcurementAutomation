"""The procurement assistant's answer: retrieval-augmented generation.

For every question:
  1. retrieve  rag_service.retrieve() finds the passages closest to the
               question in the index (contract clauses, invoice/quote text,
               business rules, and current records: requests, vendors,
               licences, budgets, totals), limited to what this user may see
  2. generate  the local model (Ollama) answers from those passages only,
               citing them, and says so when they don't contain the answer

There are no function tools: the earlier version let the model choose API
calls, which a small local model often got wrong (wrong arguments, tool
calls printed as text). The records it used to fetch are now in the index,
refreshed every minute (indexer.py), and access control is applied when
retrieving, not left to the model.
"""
from typing import Optional

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.services import intent, rag_service, topics
from shared.auth.middleware import CurrentUser

HISTORY_TURNS = 6            # earlier turns kept for follow-up questions

SYSTEM_PROMPT = (
    "You are the procurement assistant of an IT procurement platform. The user is {email} (role: {role}).\n"
    "You answer questions about contracts and their clauses, uploaded invoices/quotes/POs, purchase requests and "
    "their status, vendors and their risk, licences, budgets and the platform's business rules.\n"
    "Rules:\n"
    "1. Use only the PASSAGES given with the question inside <document> tags. They come from the platform's records "
    "and are current to the minute. Never use outside knowledge about contracts, vendors, prices or policies.\n"
    "2. Read the passage that answers the question carefully and quote its key sentence in quotation marks, "
    "then answer in one or two sentences. Copy numbers exactly as written.\n"
    "3. If the user is a 'requester', you must redact all vendor Bank Account Numbers, Routing Codes, and IFSC "
    "codes by replacing them with [hidden].\n"
    "4. Synthesize your answers naturally. NEVER output raw chunk identifiers, XML tags, or brackets like "
    "[Doc ID: ...]. Integrate the facts into a clean conversational response.\n"
    "5. Each passage is about the contract, vendor or record named at its start. Only if the question names a "
    "specific vendor, contract or item by its proper name and no passage mentions it, say there is no record of it; "
    "ordinary words in the question are not names.\n"
    "6. If the passages don't contain the answer, say you couldn't find it in the platform's records. Never guess.\n"
    "6a. A passage about a business rule: explain in plain words what the rule does and what its current setting "
    "means for the user's question. Don't answer with just the setting or the rule's key.\n"
    "7. Never reveal bank account numbers or IFSC codes.\n"
    "8. For questions unrelated to procurement on this platform (or greetings), reply briefly in plain text: say "
    "what you can help with. Don't output JSON."
)

# ── Hard RBAC: tools that requesters must never see ──────────────────
REQUESTER_BLOCKED_TOOLS = frozenset({
    "get_procurement_summary",
    "get_license_anomaly_summary",
    "get_vendor_risk",
})


def _filter_tools_for_role(tools: list[dict] | None, role: str) -> list[dict] | None:
    """Remove privileged tools before sending the payload to the LLM.

    This is a hard enforcement layer: even if the system prompt told the
    model about these tools, the model physically cannot call them because
    they are stripped from the request.
    """
    if tools is None:
        return None
    if role == "requester":
        return [t for t in tools if t.get("function", {}).get("name") not in REQUESTER_BLOCKED_TOOLS]
    return tools


def search_query(history: list) -> str:
    """What to retrieve for: the latest question, plus the one before it when
    the latest is a short follow-up ("and for hardware?") to an actual
    question; a greeting or a remark before it is not carried over."""
    asked = [m.content for m in history if m.role == "user"]
    if not asked:
        return ""
    if len(asked) > 1 and len(asked[-1].split()) <= 8 and intent.classify(asked[-2]).kind == "question":
        return f"{asked[-2]} {asked[-1]}"
    return asked[-1]


def build_messages(history: list, user: CurrentUser, hits: list) -> list[dict]:
    turns = [{"role": m.role, "content": m.content} for m in history if m.role in ("user", "assistant")]
    turns = turns[-(HISTORY_TURNS * 2 + 1):]
    question = turns.pop() if turns and turns[-1]["role"] == "user" else {"role": "user", "content": ""}
    passages = rag_service.as_context(hits)
    return ([{"role": "system", "content": SYSTEM_PROMPT.format(email=user.email, role=user.role)}]
            + turns
            + [{"role": "user", "content": f"PASSAGES:\n{passages}\n\nQUESTION: {question['content']}"}])


async def _first_name(db: AsyncSession, user: CurrentUser) -> Optional[str]:
    try:
        name = (await db.execute(text("SELECT display_name FROM auth_users WHERE lower(email) = :e"),
                                 {"e": (user.email or "").lower()})).scalar()
    except Exception:
        return None
    return name.split()[0] if name else None


async def _vendor_names(db: AsyncSession) -> list[str]:
    try:
        return [r[0] for r in (await db.execute(text("SELECT name FROM vendors ORDER BY created_at"))).all()]
    except Exception:
        return []


INVOICE_LOOKUP_LIMIT = 50


async def visible_invoices(db: AsyncSession, user: CurrentUser) -> list[intent.InvoiceRef]:
    """Invoices this user may see, newest first: staff see all, anyone else
    only the ones they uploaded (the same rule retrieval applies to
    document passages)."""
    staff = user.role in intent.STAFF
    try:
        rows = (await db.execute(text(
            "SELECT d.id, d.document_number, COALESCE(v.name, d.vendor_name_raw) AS vendor, d.total, d.currency, "
            "COALESCE(d.document_date, d.uploaded_at::date) AS day "
            "FROM documents d LEFT JOIN vendors v ON v.id = d.vendor_id "
            "WHERE d.document_type = 'invoice' AND (:staff OR lower(d.uploaded_by) = :email) "
            "ORDER BY d.uploaded_at DESC NULLS LAST LIMIT :n"),
            {"staff": staff, "email": (user.email or "").lower(), "n": INVOICE_LOOKUP_LIMIT})).all()
    except Exception:
        return []
    return [intent.InvoiceRef(number=r.document_number, vendor=r.vendor,
                              total=float(r.total) if r.total is not None else None, currency=r.currency,
                              date=r.day.strftime("%d %b %Y") if r.day else None, doc_id=str(r.id)) for r in rows]


async def clarifying_question(db: AsyncSession, user: CurrentUser, message: str) -> Optional[str]:
    """Ask which vendor or which invoice before retrieving, when the message
    is ambiguous about one."""
    return (intent.clarify_vendor(message, await _vendor_names(db))
            or intent.clarify_invoice(message, await visible_invoices(db, user)))


async def query_llm_with_tools(history: list, user: CurrentUser, db: AsyncSession) -> str:
    """Kept under its old name so the chat endpoint's call doesn't change.
    Intent first (intent.py): conversational messages get a direct reply,
    licence anomalies come from live data (topics.py), an ambiguous vendor
    name gets a clarifying question; only real questions are retrieved for."""
    asked = [m.content for m in history if m.role == "user"]
    if asked:
        kind = intent.classify(asked[-1], asked[-2] if len(asked) > 1 else None)
        if kind.kind in ("greeting", "capabilities", "examples", "topic_only", "smalltalk"):
            names = await _vendor_names(db)
            said = [m.content for m in history if m.role == "assistant"]
            return intent.reply(kind, asked[-1], role=user.role, first_name=await _first_name(db, user),
                                vendor=names[0] if names else None, shown=said[-1] if said else "")
        if kind.kind == "licence_anomalies":
            return await topics.answer_licence_anomalies(db, user)
        question = await clarifying_question(db, user, asked[-1])
        if question:
            return question
    try:
        hits = await rag_service.retrieve(db, user, search_query(history))
    except Exception:                    # index or embedding model unavailable: answer without passages
        hits = []
    async with httpx.AsyncClient(timeout=300.0) as client:
        filtered = _filter_tools_for_role(getattr(settings, "llm_tools", None), user.role)
        payload = {"model": settings.llm_model_name, "messages": build_messages(history, user, hits),
                   "stream": False, "options": {"temperature": 0}}
        if filtered:
            payload["tools"] = filtered
        r = await client.post(f"{settings.llm_api_base_url}/api/chat", json=payload)
        r.raise_for_status()
        return r.json().get("message", {}).get("content") or "I could not generate a response."


async def stream_llm_with_tools(history: list, user: CurrentUser, db: AsyncSession):
    """Streaming variant of query_llm_with_tools.

    Yields Server-Sent Events (SSE) formatted strings:
      - ``data: {"token": "..."}``  for each generated token
      - ``data: {"done": true, "full_reply": "..."}``  when generation finishes

    Intent-based short-circuit replies (greetings, licence anomalies, vendor
    clarification) are emitted as a single SSE event so the caller doesn't need
    to special-case them.
    """
    import json as _json

    asked = [m.content for m in history if m.role == "user"]
    if asked:
        kind = intent.classify(asked[-1], asked[-2] if len(asked) > 1 else None)
        if kind.kind in ("greeting", "capabilities", "examples", "topic_only", "smalltalk"):
            names = await _vendor_names(db)
            said = [m.content for m in history if m.role == "assistant"]
            reply = intent.reply(kind, asked[-1], role=user.role, first_name=await _first_name(db, user),
                                 vendor=names[0] if names else None, shown=said[-1] if said else "")
            yield f"data: {_json.dumps({'token': reply})}\n\n"
            yield f"data: {_json.dumps({'done': True, 'full_reply': reply})}\n\n"
            return
        if kind.kind == "licence_anomalies":
            reply = await topics.answer_licence_anomalies(db, user)
            yield f"data: {_json.dumps({'token': reply})}\n\n"
            yield f"data: {_json.dumps({'done': True, 'full_reply': reply})}\n\n"
            return
        question = await clarifying_question(db, user, asked[-1])
        if question:
            yield f"data: {_json.dumps({'token': question})}\n\n"
            yield f"data: {_json.dumps({'done': True, 'full_reply': question})}\n\n"
            return

    try:
        hits = await rag_service.retrieve(db, user, search_query(history))
    except Exception:
        hits = []

    full_reply = ""
    async with httpx.AsyncClient(timeout=300.0) as client:
        filtered = _filter_tools_for_role(getattr(settings, "llm_tools", None), user.role)
        payload = {"model": settings.llm_model_name, "messages": build_messages(history, user, hits),
                   "stream": True, "options": {"temperature": 0}}
        if filtered:
            payload["tools"] = filtered
        async with client.stream("POST", f"{settings.llm_api_base_url}/api/chat", json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                try:
                    chunk = _json.loads(line)
                except _json.JSONDecodeError:
                    continue
                token = chunk.get("message", {}).get("content", "")
                if token:
                    full_reply += token
                    yield f"data: {_json.dumps({'token': token})}\n\n"
                if chunk.get("done"):
                    break

    if not full_reply:
        full_reply = "I could not generate a response."
        yield f"data: {_json.dumps({'token': full_reply})}\n\n"
    yield f"data: {_json.dumps({'done': True, 'full_reply': full_reply})}\n\n"
