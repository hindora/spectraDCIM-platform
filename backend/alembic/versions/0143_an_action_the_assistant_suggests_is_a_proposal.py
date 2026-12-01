"""An action the assistant suggests is a proposal a person confirms.

The assistant cannot change anything. What it can do, when an operator asks
for it, is put a proposal in front of them: acknowledge this alarm, open a
ticket for it, write this closing note. A proposal is a row here and a card
in the conversation. It does nothing until its owner confirms it, and the
confirmation runs the same code the page's own button runs, as that person
(docs/41 section 6).

`state` is the whole life of one:

  proposed     shown, waiting for its owner
  in_progress  confirmed; the action is running
  succeeded    done, and the platform said so
  requested    handed on and not yet confirmed done (a ticket is queued)
  failed       the action was refused or did not happen; `detail` says why
  dismissed    its owner said no
  expired      nobody confirmed it in time
  withdrawn    the answer that carried it was never shown

A proposal can be confirmed once, by the person it was made for, before it
expires - the UPDATE that claims it checks all three.

Revision ID: 0143
Revises: 0142
"""

from __future__ import annotations

from alembic import op

revision = "0143"
down_revision = "0142"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE ai_action_proposal (
            id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            conversation_id uuid        NOT NULL REFERENCES ai_conversation(id) ON DELETE CASCADE,
            -- The answer that carried it. NULL until that answer is stored.
            message_id      bigint      REFERENCES ai_message(id) ON DELETE CASCADE,
            incident_id     uuid        NOT NULL,
            username        text        NOT NULL,
            kind            text        NOT NULL,
            alarm_id        uuid,
            -- What the card says it will do, written when it was proposed.
            label           text        NOT NULL,
            payload         jsonb       NOT NULL DEFAULT '{}'::jsonb,
            state           text        NOT NULL DEFAULT 'proposed',
            detail          text,
            result          jsonb,
            created_at      timestamptz NOT NULL DEFAULT now(),
            expires_at      timestamptz NOT NULL,
            decided_at      timestamptz,
            CONSTRAINT ck_ai_action_proposal_kind CHECK (
                kind IN ('acknowledge', 'create_ticket', 'closing_note')),
            CONSTRAINT ck_ai_action_proposal_state CHECK (state IN (
                'proposed', 'in_progress', 'succeeded', 'requested', 'failed',
                'dismissed', 'expired', 'withdrawn'))
        )
    """)
    op.execute("""
        CREATE INDEX ix_ai_action_proposal_conversation
            ON ai_action_proposal (conversation_id, created_at)
    """)
    op.execute("CREATE INDEX ix_ai_action_proposal_message ON ai_action_proposal (message_id)")


def downgrade() -> None:
    op.execute("DROP TABLE ai_action_proposal")
