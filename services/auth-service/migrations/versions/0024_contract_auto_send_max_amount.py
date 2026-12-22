"""Business rule contract.auto_send_max_amount: the largest contract (INR,
the request's amount) sent for signature automatically after approval. A
larger one stays a draft for finance to review and send. 0 = no limit.
Insert-only, idempotent.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-22
"""
from alembic import op
import sqlalchemy as sa

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

RULES = [
    ("contract.auto_send_max_amount", "contract", "Contract Auto-Send Max Amount (INR)",
     "Contracts up to this amount are generated and sent for signature automatically after approval; "
     "larger ones wait as a draft for finance to review and send (0 = no limit)",
     "float", "50000", 0, None),
]


def upgrade():
    for key, category, name, description, vtype, value, lo, hi in RULES:
        op.execute(sa.text(
            "INSERT INTO business_rules (id, rule_key, category, display_name, description, value_type, "
            "current_value, default_value, min_value, max_value) VALUES (gen_random_uuid(), "
            ":key, :category, :name, :description, :vtype, CAST(:value AS jsonb), CAST(:value AS jsonb), :lo, :hi) "
            "ON CONFLICT (rule_key) DO NOTHING"
        ).bindparams(key=key, category=category, name=name, description=description, vtype=vtype,
                     value=value, lo=lo, hi=hi))


def downgrade():
    for key, *_ in RULES:
        op.execute(sa.text("DELETE FROM business_rule_history WHERE rule_key = :key").bindparams(key=key))
        op.execute(sa.text("DELETE FROM business_rules WHERE rule_key = :key").bindparams(key=key))
