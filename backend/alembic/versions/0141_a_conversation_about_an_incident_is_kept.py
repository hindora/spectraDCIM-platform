"""A conversation with the assistant about an incident is kept.

Three tables (docs/41 section 5.8):

`ai_conversation` - one person's conversation about one incident. Private to
that person: the plan's decision, 2026-12-01. At most one is open per person
per incident; a full one is closed and a new one started.

`ai_message` - every message, in the order it happened. `content` is the
provider's own message, complete, because a conversation is continued by
sending back exactly what the model was sent and what it said - a model's
reply can hold parts that are only valid replayed unchanged. `text` is what
the page shows: the operator's question, or the answer. A message with no
`text` is plumbing (a lookup and its result) and is replayed, not shown.

`ai_tool_call` - each lookup an answer made: what was asked, how long it
took, and the ids it returned. With `cited` on the answer this is what
answers "why did it say that?" afterwards.

Revision ID: 0141
Revises: 0140
"""

from __future__ import annotations

from alembic import op

revision = "0141"
down_revision = "0140"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE ai_conversation (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            incident_id   uuid        NOT NULL REFERENCES anomaly_incident(id) ON DELETE CASCADE,
            username      text        NOT NULL,
            -- What it was held with. A provider can be deleted; the record of
            -- which model answered must not go with it.
            provider_kind text        NOT NULL,
            provider_name text        NOT NULL,
            model         text        NOT NULL,
            leaves_site   boolean     NOT NULL,
            questions     integer     NOT NULL DEFAULT 0,
            created_at    timestamptz NOT NULL DEFAULT now(),
            last_at       timestamptz NOT NULL DEFAULT now(),
            closed_at     timestamptz
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_ai_conversation_open
            ON ai_conversation (incident_id, username) WHERE closed_at IS NULL
    """)
    op.execute("""
        CREATE TABLE ai_message (
            id              bigserial PRIMARY KEY,
            conversation_id uuid        NOT NULL REFERENCES ai_conversation(id) ON DELETE CASCADE,
            role            text        NOT NULL,
            content         jsonb       NOT NULL,
            text            text,
            -- An answer's outcome: answered, rejected, declined, too_long,
            -- gave_up. NULL on everything that is not an answer.
            status          text,
            cited           jsonb,
            data_age_s      double precision,
            read_at         timestamptz,
            tokens_in       integer,
            tokens_out      integer,
            detail          text,
            helpful         boolean,
            feedback        text,
            created_at      timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_ai_message_role CHECK (role IN ('user', 'assistant', 'tool'))
        )
    """)
    op.execute("CREATE INDEX ix_ai_message_conversation ON ai_message (conversation_id, id)")
    op.execute("""
        CREATE TABLE ai_tool_call (
            id            bigserial PRIMARY KEY,
            message_id    bigint      NOT NULL REFERENCES ai_message(id) ON DELETE CASCADE,
            tool          text        NOT NULL,
            args          jsonb,
            ok            boolean     NOT NULL,
            ms            integer     NOT NULL,
            result_bytes  integer     NOT NULL,
            ids           jsonb       NOT NULL DEFAULT '[]'::jsonb
        )
    """)
    op.execute("CREATE INDEX ix_ai_tool_call_message ON ai_tool_call (message_id)")


def downgrade() -> None:
    op.execute("DROP TABLE ai_tool_call")
    op.execute("DROP TABLE ai_message")
    op.execute("DROP TABLE ai_conversation")
