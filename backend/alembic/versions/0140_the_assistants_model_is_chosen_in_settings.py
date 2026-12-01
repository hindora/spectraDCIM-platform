"""The language model the assistant uses is configured in Settings, not in code.

The explainer's model lived in the environment (`DCIM_ANOMALY_EXPLAINER*`):
one provider, chosen at deploy time, changed by a restart. An estate that may
not send data off site and one that may are the same software, and which they
are is an administrator's decision, made in the product, tested there and
audited there (docs/41 section 4).

One row per configured provider. At most one is in use (the partial unique
index), and none in use means the assistant is off - which is how every
install starts.

The API key is sealed with the credential key, like every other secret here;
`api_key_hint` is the only trace of it the API returns.

The `tested_*` columns are the last connection test. They are cleared by any
change to what was tested (address, model, key), so "tested" always means
"this configuration answered", and a provider can only be put in use while
that is true.

Revision ID: 0140
Revises: 0139
"""

from __future__ import annotations

from alembic import op

revision = "0140"
down_revision = "0139"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE llm_provider (
            id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            name            text        NOT NULL,
            kind            text        NOT NULL,
            base_url        text        NOT NULL DEFAULT '',
            model           text        NOT NULL DEFAULT '',
            api_key_secret  bytea,
            api_key_hint    text,
            -- The model runs on the operator's own servers: nothing sent to it
            -- leaves the site. Declared by the administrator for a
            -- self-hosted endpoint; always false for a vendor's API.
            on_site         boolean     NOT NULL DEFAULT false,
            timeout_s       integer     NOT NULL DEFAULT 60,
            is_active       boolean     NOT NULL DEFAULT false,
            tested_at       timestamptz,
            tested_ok       boolean,
            tested_detail   text,
            tested_ms       integer,
            tested_by       text,
            created_at      timestamptz NOT NULL DEFAULT now(),
            created_by      text,
            updated_at      timestamptz NOT NULL DEFAULT now(),
            updated_by      text,
            CONSTRAINT ck_llm_provider_kind CHECK (
                kind IN ('anthropic', 'openai', 'gemini', 'openai_compatible')),
            CONSTRAINT ck_llm_provider_timeout CHECK (timeout_s BETWEEN 5 AND 600)
        )
    """)
    # Names differ by more than case, so two rows cannot be told apart only
    # by a capital letter in a list an administrator picks from.
    op.execute("CREATE UNIQUE INDEX uq_llm_provider_name ON llm_provider (lower(name))")
    op.execute("""
        CREATE UNIQUE INDEX uq_llm_provider_one_active
            ON llm_provider (is_active) WHERE is_active
    """)


def downgrade() -> None:
    op.execute("DROP TABLE llm_provider")
