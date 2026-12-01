"""The assistant may propose an action on equipment, when an admin allows it.

Phase 4 of docs/41. Until now a proposal could acknowledge, ticket or note:
things that change a record. Switching a PDU outlet or restarting a server
changes a machine, so two things are added:

- a fourth kind of proposal, `device_action`;
- a switch, off on every install, that an administrator turns on before the
  assistant is offered that kind at all. With it off the assistant still
  answers and still proposes the three record-keeping actions.

The switch is instance-wide for now. Users have a role and no site, so a
per-site switch would have nothing to be per.

Revision ID: 0144
Revises: 0143
"""

from __future__ import annotations

from alembic import op

revision = "0144"
down_revision = "0143"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE ai_action_proposal DROP CONSTRAINT ck_ai_action_proposal_kind")
    op.execute("""
        ALTER TABLE ai_action_proposal ADD CONSTRAINT ck_ai_action_proposal_kind CHECK (
            kind IN ('acknowledge', 'create_ticket', 'closing_note', 'device_action'))
    """)
    op.execute("""
        ALTER TABLE instance_setting
            ADD COLUMN assistant_device_actions boolean NOT NULL DEFAULT false,
            ADD COLUMN assistant_device_actions_by text,
            ADD COLUMN assistant_device_actions_at timestamptz
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE instance_setting
            DROP COLUMN assistant_device_actions_at,
            DROP COLUMN assistant_device_actions_by,
            DROP COLUMN assistant_device_actions
    """)
    op.execute("DELETE FROM ai_action_proposal WHERE kind = 'device_action'")
    op.execute("ALTER TABLE ai_action_proposal DROP CONSTRAINT ck_ai_action_proposal_kind")
    op.execute("""
        ALTER TABLE ai_action_proposal ADD CONSTRAINT ck_ai_action_proposal_kind CHECK (
            kind IN ('acknowledge', 'create_ticket', 'closing_note'))
    """)
