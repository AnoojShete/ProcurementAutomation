"""Is this vendor who it says it is? Checks at onboarding that need no paid
service, aimed at the usual impostor patterns (TODO VEND-2):

  disposable_email     contact on a throwaway mailbox service       -> blocks
  free_mail            a registered company on gmail/yahoo/outlook…  -> confirm
  domain_mismatch      email domain isn't the website's domain       -> confirm
  domain_lookalike     website/email domain one or two letters off   -> confirm
                       an existing vendor's domain (acme-corp.co vs
                       acmecorp.com)
  bank_account_in_use  the bank account is already on file for a     -> confirm
                       different vendor (live, or a pending change)

The ones marked "confirm" can be genuine (a sole trader on Gmail, a group
company paid into the parent's account), so the onboarder ticks each one,
and the confirmation is recorded in the vendor's audit log.
Registry lookups (GSTIN on the GST portal, MCA company record, penny-drop
account-name match) need paid or authenticated APIs and stay as listed in
docs/TODO.md VEND-2.
"""
from typing import Iterable, Optional

from rapidfuzz import fuzz
from sqlalchemy import text

FREE_MAIL = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "yahoo.in", "ymail.com", "rocketmail.com",
    "outlook.com", "hotmail.com", "live.com", "msn.com", "icloud.com", "me.com", "aol.com", "rediffmail.com",
    "protonmail.com", "proton.me", "zoho.com", "zohomail.in", "gmx.com", "mail.com", "yandex.com", "tutanota.com",
})
DISPOSABLE_MAIL = frozenset({
    "mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com", "temp-mail.org", "yopmail.com",
    "trashmail.com", "sharklasers.com", "getnada.com", "dispostable.com", "maildrop.cc", "throwawaymail.com",
    "fakeinbox.com", "mintemail.com", "emailondeck.com", "tempmailo.com",
})
# Domains at least this similar to an existing vendor's (0-100), but not the
# same, look like an imitation.
LOOKALIKE_DOMAIN_MIN = 85
# Two-part public suffixes, so "acme.co.in" is compared as "acme.co.in", not "co.in".
_TWO_PART_SUFFIXES = ("co.in", "co.uk", "com.au", "co.jp", "com.sg", "org.in", "net.in", "gov.in", "ac.in", "co.nz")

CONFIRMABLE = ("free_mail", "domain_mismatch", "domain_lookalike", "bank_account_in_use")


def registrable_domain(value: Optional[str]) -> Optional[str]:
    """'https://www.Acme.co.in/about' or 'ops@mail.acme.co.in' -> 'acme.co.in'."""
    if not value:
        return None
    v = value.strip().lower()
    if "@" in v:
        v = v.rsplit("@", 1)[1]
    v = v.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0].strip(".")
    parts = [p for p in v.split(".") if p]
    if len(parts) < 2:
        return None
    keep = 3 if ".".join(parts[-2:]) in _TWO_PART_SUFFIXES and len(parts) >= 3 else 2
    return ".".join(parts[-keep:])


def _label(domain: str) -> str:
    """The name part of a domain, without its suffix: 'acme-corp.co' -> 'acmecorp'."""
    first = domain.split(".", 1)[0]
    return first.replace("-", "")


def email_checks(contact_email: Optional[str], website: Optional[str], gstin: Optional[str]) -> tuple[list, list]:
    """(errors, warnings) from the contact email and website alone."""
    errors, warnings = [], []
    mail = registrable_domain(contact_email) if contact_email and "@" in contact_email else None
    site = registrable_domain(website)
    if mail in DISPOSABLE_MAIL:
        errors.append({"field": "contact_email",
                       "message": f"{mail} is a throwaway mailbox service; a supplier needs a mailbox it keeps."})
        return errors, warnings
    if mail in FREE_MAIL:
        who = "a GST-registered business" if gstin else "a business"
        warnings.append({"code": "free_mail", "field": "contact_email",
                         "message": f"The contact uses a free mailbox ({mail}), unusual for {who}. "
                                    "Confirm the vendor by phone from an independent source."})
    elif mail and site and mail != site:
        warnings.append({"code": "domain_mismatch", "field": "contact_email",
                         "message": f"The email domain ({mail}) isn't the website's ({site}). "
                                    "Check both belong to the vendor."})
    return errors, warnings


def lookalike_domains(domains: Iterable[str], existing: list) -> list:
    """Warnings for domains that imitate an existing vendor's (existing:
    objects with .name, .id, .website, .contact_email)."""
    out, seen = [], set()
    for domain in {d for d in domains if d and d not in FREE_MAIL}:
        for v in existing:
            for theirs in {registrable_domain(getattr(v, "website", None)),
                           registrable_domain(getattr(v, "contact_email", None))}:
                if not theirs or theirs in FREE_MAIL or theirs == domain or (domain, theirs) in seen:
                    continue
                same_name = _label(domain) == _label(theirs)          # acme.co vs acme.com
                score = fuzz.ratio(_label(domain), _label(theirs))
                if same_name or score >= LOOKALIKE_DOMAIN_MIN:
                    seen.add((domain, theirs))
                    out.append({"code": "domain_lookalike", "field": "website", "vendor_id": str(v.id),
                                "message": f"{domain} looks like {theirs}, the domain of existing vendor "
                                           f"“{v.name}”. Impostors register near-copies; check it's genuine."})
    return out


async def bank_account_owners(db, account: Optional[str]) -> list[tuple[str, str]]:
    """[(vendor id, name)] that already use this account number, live or in
    a pending change."""
    if not account:
        return []
    rows = (await db.execute(text(
        "SELECT DISTINCT v.id::text, v.name FROM vendors v "
        "LEFT JOIN vendor_payment_change_requests c ON c.vendor_id = v.id AND c.status = 'pending' "
        "WHERE v.status <> 'offboarded' AND (v.bank_account_number = :a OR c.new_bank_account_number = :a)"),
        {"a": account.strip()})).all()
    return [(r[0], r[1]) for r in rows]


async def account_also_on(db, change) -> list[dict]:
    """For a pending bank-detail change: the other vendors that already use
    its new account, shown to the verifier (VEND-2)."""
    if getattr(change, "status", None) != "pending":
        return []
    owners = await bank_account_owners(db, getattr(change, "new_bank_account_number", None))
    return [{"vendor_id": vid, "name": name} for vid, name in owners if vid != str(change.vendor_id)]


def bank_account_warning(owners: list[tuple[str, str]]) -> list:
    if not owners:
        return []
    names = ", ".join(f"“{n}”" for _, n in owners[:3])
    return [{"code": "bank_account_in_use", "field": "bank_account_number", "vendor_id": owners[0][0],
             "message": f"This bank account is already on file for {names}. Two vendors paid into one account "
                        "is a common invoice-fraud pattern; only continue if they are the same group."}]
