"""Conversations with the assistant, kept (migration 0141).

A conversation is one person's, about one incident. Reading one that is not
yours returns nothing: every query here takes the username, so privacy is in
the WHERE clause, not in a check a caller might forget.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant import actions
from app.assistant.loop import Reply
from app.llm.providers import Provider

#: Questions in one conversation. A conversation is sent whole with every
#: question, and it is never trimmed - cutting the front off a conversation
#: changes what the model's earlier replies were replies to. So it has a
#: length, and past it a new one is started.
MAX_QUESTIONS = 20

_CONV = """id::text AS id, incident_id::text AS incident_id, username, provider_kind,
           provider_name, model, leaves_site, questions, created_at, last_at, closed_at"""


def _when(value: Any) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


async def open_for(session: AsyncSession, incident_id: str, username: str,
                   provider: Provider, *, fresh: bool = False) -> dict[str, Any]:
    """This person's open conversation about this incident, started if there
    is none. `fresh` closes the open one first.

    A conversation belongs to the model it was held with: its stored messages
    are in that provider's own form. If the provider in use is now a
    different kind, the old conversation is closed and a new one begins,
    rather than sending one provider another's messages.
    """
    row = (await session.execute(text(f"""
        SELECT {_CONV} FROM ai_conversation
         WHERE incident_id = CAST(:inc AS uuid) AND username = :user AND closed_at IS NULL
    """), {"inc": incident_id, "user": username})).mappings().first()
    if row is not None and (fresh or row["provider_kind"] != provider.kind):
        await session.execute(text(
            "UPDATE ai_conversation SET closed_at = now() WHERE id = CAST(:id AS uuid)"),
            {"id": row["id"]})
        row = None
    if row is None:
        row = (await session.execute(text(f"""
            INSERT INTO ai_conversation (incident_id, username, provider_kind,
                                         provider_name, model, leaves_site)
            VALUES (CAST(:inc AS uuid), :user, :kind, :name, :model, :leaves)
            RETURNING {_CONV}
        """), {"inc": incident_id, "user": username, "kind": provider.kind,
               "name": provider.name, "model": provider.model,
               "leaves": provider.leaves_site})).mappings().one()
    return dict(row)


async def get(session: AsyncSession, conversation_id: str, username: str) -> dict[str, Any] | None:
    row = (await session.execute(text(f"""
        SELECT {_CONV} FROM ai_conversation
         WHERE id = CAST(:id AS uuid) AND username = :user
    """), {"id": conversation_id, "user": username})).mappings().first()
    return dict(row) if row else None


async def shown(session: AsyncSession, conversation_id: str) -> list[dict[str, Any]]:
    """What the page shows: the questions and the answers, oldest first."""
    rows = (await session.execute(text("""
        SELECT m.id, m.role, m.text, m.status, m.cited, m.data_age_s, m.read_at,
               m.helpful, m.created_at, m.tokens_in, m.tokens_out,
               m.requests, m.model_ms, m.total_ms,
               COALESCE((SELECT jsonb_agg(jsonb_build_object(
                             'tool', t.tool, 'ok', t.ok, 'ms', t.ms, 'ids', t.ids)
                             ORDER BY t.id)
                           FROM ai_tool_call t WHERE t.message_id = m.id), '[]'::jsonb) AS lookups
          FROM ai_message m
         WHERE m.conversation_id = CAST(:id AS uuid) AND m.text IS NOT NULL
         ORDER BY m.id
    """), {"id": conversation_id})).mappings().all()
    cards: dict[int, list[dict[str, Any]]] = {}
    for p in await actions.for_conversation(session, conversation_id):
        cards.setdefault(p.pop("message_id"), []).append(p)
    return [{**dict(r), "proposals": cards.get(r["id"], [])} for r in rows]


async def history(session: AsyncSession, conversation_id: str) -> list[dict[str, Any]]:
    """Every message as the provider had it, in order: what is sent back
    with the next question, unchanged."""
    rows = (await session.execute(text("""
        SELECT content FROM ai_message
         WHERE conversation_id = CAST(:id AS uuid) ORDER BY id
    """), {"id": conversation_id})).scalars().all()
    return [r if isinstance(r, dict) else json.loads(r) for r in rows]


async def append(session: AsyncSession, conversation_id: str, question: str,
                 reply: Reply) -> int:
    """Store one answered question: the turn's messages in order, the answer
    marked as the one the page shows, and its lookups. Returns the answer's
    message id. The caller commits."""
    answer_id = 0
    last = len(reply.messages) - 1
    for i, message in enumerate(reply.messages):
        is_question, is_answer = i == 0, i == last
        role = message.get("role") or "user"
        params: dict[str, Any] = {
            "conv": conversation_id,
            "role": role if role in ("user", "assistant", "tool") else "user",
            "content": json.dumps(message, default=str),
            "text": question if is_question else (reply.text if is_answer else None),
            "status": reply.status if is_answer else None,
            "cited": json.dumps(reply.cited) if is_answer else None,
            "age": reply.data_age_s if is_answer else None,
            # A datetime, not its text: the driver does not parse a string
            # for a timestamp parameter, and the first real question failed
            # on exactly that (2026-12-01).
            "read_at": _when(reply.read_at) if is_answer else None,
            "tin": reply.tokens_in if is_answer else None,
            "tout": reply.tokens_out if is_answer else None,
            "requests": reply.requests if is_answer else None,
            "model_ms": reply.model_ms if is_answer else None,
            "total_ms": reply.total_ms if is_answer else None,
            "detail": (reply.detail or None) if is_answer else None,
        }
        mid = (await session.execute(text("""
            INSERT INTO ai_message (conversation_id, role, content, text, status, cited,
                                    data_age_s, read_at, tokens_in, tokens_out, detail,
                                    requests, model_ms, total_ms)
            VALUES (CAST(:conv AS uuid), :role, CAST(:content AS jsonb), :text, :status,
                    CAST(:cited AS jsonb), :age, :read_at,
                    :tin, :tout, :detail, :requests, :model_ms, :total_ms)
            RETURNING id
        """), params)).scalar_one()
        if is_answer:
            answer_id = mid
    for lk in reply.lookups:
        await session.execute(text("""
            INSERT INTO ai_tool_call (message_id, tool, args, ok, ms, result_bytes, ids)
            VALUES (:mid, :tool, CAST(:args AS jsonb), :ok, :ms, :bytes, CAST(:ids AS jsonb))
        """), {"mid": answer_id, "tool": lk.tool,
               "args": json.dumps(lk.args, default=str), "ok": lk.ok, "ms": lk.ms,
               "bytes": lk.result_bytes, "ids": json.dumps(lk.ids)})
    await session.execute(text("""
        UPDATE ai_conversation SET questions = questions + 1, last_at = now()
         WHERE id = CAST(:id AS uuid)
    """), {"id": conversation_id})
    return answer_id


async def set_feedback(session: AsyncSession, message_id: int, username: str,
                       helpful: bool, reason: str | None) -> bool:
    """Mark one of your own answers helpful or not. False when it is not
    yours, or not an answer."""
    row = (await session.execute(text("""
        UPDATE ai_message m SET helpful = :helpful, feedback = :reason
          FROM ai_conversation c
         WHERE m.id = :id AND c.id = m.conversation_id AND c.username = :user
           AND m.role = 'assistant' AND m.status IS NOT NULL
        RETURNING m.id
    """), {"id": message_id, "user": username, "helpful": helpful,
           "reason": reason})).first()
    return row is not None


async def usage(session: AsyncSession, *, days: int = 7) -> dict[str, Any]:
    """What the assistant has cost and how long it has taken, for an
    administrator: by day, and the latest answers one by one.

    Only answers that were stored are here. A question whose model could not
    be reached keeps nothing (it is in the log), so a day of failures reads
    as a quiet day - the totals say how many answers, not how many attempts.
    """
    by_day = (await session.execute(text("""
        SELECT date_trunc('day', m.created_at) AS day,
               count(*) AS answers,
               count(*) FILTER (WHERE m.status = 'answered') AS answered,
               count(*) FILTER (WHERE m.status = 'rejected') AS rejected,
               count(*) FILTER (WHERE m.status NOT IN ('answered', 'rejected')) AS other,
               sum(m.tokens_in) AS tokens_in, sum(m.tokens_out) AS tokens_out,
               sum(m.requests) AS requests,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY m.model_ms) AS median_model_ms,
               max(m.model_ms) AS slowest_model_ms,
               count(*) FILTER (WHERE m.helpful) AS helpful,
               count(*) FILTER (WHERE m.helpful = false) AS not_helpful
          FROM ai_message m
         WHERE m.status IS NOT NULL
           AND m.created_at > now() - make_interval(days => :days)
         GROUP BY 1 ORDER BY 1 DESC
    """), {"days": days})).mappings().all()
    latest = (await session.execute(text("""
        SELECT m.id, m.created_at, c.username, c.model, c.provider_name, m.status,
               m.requests, m.model_ms, m.total_ms, m.tokens_in, m.tokens_out,
               (SELECT count(*) FROM ai_tool_call t WHERE t.message_id = m.id) AS lookups,
               m.helpful
          FROM ai_message m JOIN ai_conversation c ON c.id = m.conversation_id
         WHERE m.status IS NOT NULL
         ORDER BY m.id DESC LIMIT 25
    """))).mappings().all()
    return {"days": days, "by_day": [dict(r) for r in by_day],
            "latest": [dict(r) for r in latest]}
