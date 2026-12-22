"""VEND-2: impostor checks at onboarding: throwaway and free mailboxes,
email vs website domain, look-alike domains, and a bank account already on
another vendor. Each "confirm" warning must be ticked before onboarding."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import vendor_genuineness as g
from app.services import vendor_onboarding as vo
from app.services.vendor_onboarding import VendorProfile

GOOD_GSTIN = "27AAPFU0939F1ZV"


def run(c):
    # Not asyncio.run: it leaves no current loop, and later suites call get_event_loop().
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(c)
    finally:
        loop.close()


@pytest.mark.parametrize("value,domain", [
    ("https://www.Acme.co.in/about", "acme.co.in"),
    ("ops@mail.acme.co.in", "acme.co.in"),
    ("acmecorp.com", "acmecorp.com"),
    ("http://shop.acme-corp.co:8080", "acme-corp.co"),
    ("localhost", None),
    (None, None),
])
def test_registrable_domain(value, domain):
    assert g.registrable_domain(value) == domain


def _codes(items):
    return [i.get("code", i.get("field")) for i in items]


def test_throwaway_mailbox_blocks():
    errors, warnings = g.email_checks("billing@mailinator.com", "acme.com", GOOD_GSTIN)
    assert _codes(errors) == ["contact_email"] and warnings == []


def test_free_mailbox_for_a_registered_company_needs_confirming():
    errors, warnings = g.email_checks("acme.billing@gmail.com", "acme.com", GOOD_GSTIN)
    assert errors == [] and _codes(warnings) == ["free_mail"]
    assert "GST-registered" in warnings[0]["message"]


def test_email_and_website_on_different_domains():
    _, warnings = g.email_checks("ops@acme-billing.net", "https://acme.com", None)
    assert _codes(warnings) == ["domain_mismatch"]


@pytest.mark.parametrize("email,site", [
    ("ops@acme.com", "https://www.acme.com"),
    ("ops@mail.acme.co.in", "acme.co.in"),
    ("ops@acme.com", None),
    (None, "acme.com"),
])
def test_matching_or_partial_contact_details_are_fine(email, site):
    assert g.email_checks(email, site, GOOD_GSTIN) == ([], [])


EXISTING = [SimpleNamespace(id="v-1", name="Acme Corp", gstin=None, normalized_name=None, website="https://acmecorp.com", contact_email="ap@acmecorp.com"),
            SimpleNamespace(id="v-2", name="Solo Trader", gstin=None, normalized_name=None, website=None, contact_email="solo@gmail.com")]


@pytest.mark.parametrize("domain", ["acme-corp.co", "acmecorp.co.in", "acmecrop.com", "acmecorp.net"])
def test_lookalike_domain_of_an_existing_vendor(domain):
    out = g.lookalike_domains([domain], EXISTING)
    assert _codes(out) == ["domain_lookalike"] and out[0]["vendor_id"] == "v-1"


@pytest.mark.parametrize("domain", ["acmecorp.com", "zenith.com", "gmail.com", None])
def test_same_unrelated_or_free_domain_is_not_a_lookalike(domain):
    assert g.lookalike_domains([domain], EXISTING) == []


def test_bank_account_in_use_warning_names_the_vendor():
    out = g.bank_account_warning([("v-9", "Acme Corp")])
    assert _codes(out) == ["bank_account_in_use"] and "“Acme Corp”" in out[0]["message"]
    assert g.bank_account_warning([]) == []


def test_bank_account_lookup_covers_live_and_pending_accounts():
    db = AsyncMock()
    db.execute.return_value = MagicMock(all=MagicMock(return_value=[("v-9", "Acme Corp")]))
    assert run(g.bank_account_owners(db, " 000123456789 ")) == [("v-9", "Acme Corp")]
    sql, params = str(db.execute.call_args.args[0]), db.execute.call_args.args[1]
    assert "v.bank_account_number = :a" in sql and "c.new_bank_account_number = :a" in sql and "pending" in sql
    assert params == {"a": "000123456789"}


def _db(existing=(), account_owners=()):
    """First execute: existing vendors; second: bank-account owners."""
    db = AsyncMock()
    vendors = MagicMock()
    vendors.scalars.return_value.all.return_value = list(existing)
    owners = MagicMock(all=MagicMock(return_value=list(account_owners)))
    db.execute.side_effect = [vendors, owners]
    return db


def test_onboarding_needs_every_genuineness_warning_confirmed():
    profile = VendorProfile(name="Northwind Supplies", country="IN", gstin=GOOD_GSTIN,
                            contact_email="acmecorp.billing@gmail.com", website="https://acme-corp.co",
                            bank_account_number="000123456789", routing_code="HDFC0001234")
    check = run(vo.validate_profile(_db(EXISTING, [("v-1", "Acme Corp")]), profile))
    assert check.ok
    need = vo.required_confirmations(check)
    assert {"free_mail", "domain_lookalike", "bank_account_in_use"} <= need


def test_onboarding_with_a_throwaway_mailbox_is_refused():
    profile = VendorProfile(name="Brand New Vendor", country="IN", gstin=GOOD_GSTIN,
                            contact_email="x@yopmail.com", bank_account_number=None, routing_code=None)
    check = run(vo.validate_profile(_db([]), profile))
    assert not check.ok and any(e["field"] == "contact_email" for e in check.errors)


def test_verifier_sees_other_vendors_on_the_new_account(monkeypatch):
    owners = AsyncMock(return_value=[("v-1", "Acme Corp"), ("v-2", "Akme Supplies")])
    monkeypatch.setattr(g, "bank_account_owners", owners)
    change = SimpleNamespace(status="pending", vendor_id="v-2", new_bank_account_number="000987654321")
    assert run(g.account_also_on(None, change)) == [{"vendor_id": "v-1", "name": "Acme Corp"}]  # not itself
    done = SimpleNamespace(status="verified", vendor_id="v-2", new_bank_account_number="000987654321")
    assert run(g.account_also_on(None, done)) == []
