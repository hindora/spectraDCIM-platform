"""An operator can shelve one alarm, for a stated time and a stated reason.

ISA-18.2 gives the operator one sanctioned way to silence an alarm that is
real but cannot be acted on right now - a nuisance alarm waiting for a
technician, a condition already being worked: SHELVING. It is not clearing
(the condition is still true) and not acknowledging (which only says "I have
seen it"). The standard's conditions are that it is time-limited, that it
comes back on its own, that it carries who and why, and that shelved alarms
stay listed somewhere.

The platform already shelves for two reasons the SYSTEM decides - planned
work and a machine not yet commissioned (migrations 0046, 0075) - and
`shelved_reason IS NULL` is already the one predicate every "what is wrong
now" query uses. An operator's shelf is a third reason on the same column, so
none of those queries change.

What is new is the part only a person's shelf needs: when it ends, who set
it, and what they said.

Revision ID: 0137
Revises: 0136
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0137"
down_revision = "0136"
branch_labels = None
depends_on = None

#: Kept in step with `app.repositories.alarms.SHELVE_REASONS`.
BEFORE = ("maintenance_window", "not_commissioned")
AFTER = (*BEFORE, "operator")


def _check(reasons: tuple[str, ...]) -> str:
    return ("shelved_reason IS NULL OR shelved_reason IN "
            f"({', '.join(repr(r) for r in reasons)})")


def upgrade() -> None:
    op.add_column("alarm", sa.Column("shelved_until", sa.DateTime(timezone=True)))
    op.add_column("alarm", sa.Column("shelved_by", sa.Text))
    op.add_column("alarm", sa.Column("shelve_note", sa.Text))
    op.drop_constraint("alarm_shelved_reason_known", "alarm", type_="check")
    op.create_check_constraint("alarm_shelved_reason_known", "alarm", _check(AFTER))
    # The sweep that returns expired shelves reads only these rows.
    op.execute("""
        CREATE INDEX ix_alarm_shelved_until ON alarm (shelved_until)
         WHERE shelved_reason = 'operator'
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_alarm_shelved_until")
    op.execute("UPDATE alarm SET shelved_reason = NULL WHERE shelved_reason = 'operator'")
    op.drop_constraint("alarm_shelved_reason_known", "alarm", type_="check")
    op.create_check_constraint("alarm_shelved_reason_known", "alarm", _check(BEFORE))
    op.drop_column("alarm", "shelve_note")
    op.drop_column("alarm", "shelved_by")
    op.drop_column("alarm", "shelved_until")
