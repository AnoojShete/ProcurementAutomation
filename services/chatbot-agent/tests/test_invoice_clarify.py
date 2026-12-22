"""The assistant asks which invoice is meant when a question is about one
invoice, doesn't say which, and the asker can see several; it lists only
invoices the asker may see (staff: all, others: their own uploads)."""
import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import intent, llm_client
from app.services.intent import InvoiceRef, clarify_invoice
from shared.auth.middleware import CurrentUser

INVOICES = [
    InvoiceRef("INV-2026-0042", "Acme Cloud Pvt Ltd", 118000.0, "INR", "03 Dec 2026", "a" * 36),
    InvoiceRef("ZEN/778", "Zenith Hardware", 45999.5, "INR", "28 Nov 2026", "b" * 36),
    InvoiceRef(None, None, 1200.0, "USD", None, "c1234567" + "c" * 28),
]


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.mark.parametrize("msg", [
    "What is the status of my invoice?",
    "has the invoice been paid?",
    "show me that invoice",
    "what's the invoice amount",
    "When is this invoice due?",
])
def test_one_unnamed_invoice_gets_a_question(msg):
    q = clarify_invoice(msg, INVOICES)
    assert q and q.startswith("Which invoice do you mean?")
    assert "INV-2026-0042 · Acme Cloud Pvt Ltd · ₹118,000.00 · 03 Dec 2026" in q
    assert "DOC-c1234567 · vendor unknown · USD 1,200.00" in q


@pytest.mark.parametrize("msg", [
    "What is the status of invoice INV-2026-0042?",
    "is my invoice zen/778 paid?",
    "what's the status of the Acme invoice?",
    "the Zenith invoice, is it approved?",
    "is my invoice for 45,999.50 paid?",
    "what about DOC-c1234567, my invoice?",
    "what happened to my latest invoice?",
    "What happens if an invoice is above the PO price?",   # a rules question
    "What GST is checked on an invoice?",
    "list my invoices",                                       # plural: retrieval lists them
    "how many invoices are waiting for review?",
    "what is the status of my purchase request?",
])
def test_named_general_or_plural_questions_go_through(msg):
    assert clarify_invoice(msg, INVOICES) is None


def test_one_or_no_visible_invoice_needs_no_question():
    assert clarify_invoice("what is the status of my invoice?", INVOICES[:1]) is None
    assert clarify_invoice("what is the status of my invoice?", []) is None


def test_long_list_is_cut_to_five():
    many = [InvoiceRef(f"INV-{i}", f"Vendor {i}", 100.0 + i, "INR", None, f"{i:036d}") for i in range(12)]
    q = clarify_invoice("status of my invoice?", many)
    assert "You can see 12" in q and "INV-4 " in q and "INV-5 " not in q and "and 7 more" in q


def _db_returning(rows):
    db = AsyncMock()
    db.execute.return_value = MagicMock(all=MagicMock(return_value=rows))
    return db


def test_requester_lookup_is_limited_to_their_own_uploads():
    row = SimpleNamespace(id="d1", document_number="INV-1", vendor="Acme", total=10, currency="INR",
                          day=date(2026, 12, 3))
    db = _db_returning([row])
    got = run(llm_client.visible_invoices(db, CurrentUser(id="u", email="Riya@Example.com", role="requester")))
    sql, params = str(db.execute.call_args.args[0]), db.execute.call_args.args[1]
    assert "lower(d.uploaded_by) = :email" in sql and "document_type = 'invoice'" in sql
    assert params["staff"] is False and params["email"] == "riya@example.com"
    assert got[0].label() == "INV-1 · Acme · ₹10.00 · 03 Dec 2026"


def test_staff_lookup_sees_all():
    db = _db_returning([])
    run(llm_client.visible_invoices(db, CurrentUser(id="u", email="f@example.com", role="finance")))
    assert db.execute.call_args.args[1]["staff"] is True


def test_assistant_asks_before_retrieving(monkeypatch):
    """End to end through query_llm_with_tools: the question is returned and
    nothing is retrieved or sent to the model."""
    monkeypatch.setattr(llm_client, "_vendor_names", AsyncMock(return_value=[]))
    monkeypatch.setattr(llm_client, "visible_invoices", AsyncMock(return_value=INVOICES))
    retrieve = AsyncMock()
    monkeypatch.setattr(llm_client.rag_service, "retrieve", retrieve)
    history = [SimpleNamespace(role="user", content="What is the status of my invoice?")]
    reply = run(llm_client.query_llm_with_tools(history, CurrentUser(id="u", email="a@b.c", role="finance"), AsyncMock()))
    assert reply.startswith("Which invoice do you mean?")
    retrieve.assert_not_called()
    assert intent.classify("What is the status of my invoice?").kind == "question"
