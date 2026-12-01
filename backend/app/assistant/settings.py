"""What an administrator allows the assistant to do beyond answering.

One switch today: whether it may PROPOSE actions on equipment - switching a
PDU outlet, restarting a server (docs/41 phase 4). Off on every install.
Off, the assistant is not offered that tool at all; it cannot propose what
it has never been told exists.

A proposal is still only a card. The switch decides whether cards of that
kind can appear, not whether anything runs without a person.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def load(session: AsyncSession) -> dict[str, Any]:
    row = (await session.execute(text("""
        SELECT assistant_device_actions, assistant_device_actions_by,
               assistant_device_actions_at
          FROM instance_setting WHERE id = 1
    """))).mappings().first()
    return {
        "device_actions": bool(row["assistant_device_actions"]) if row else False,
        "device_actions_by": row["assistant_device_actions_by"] if row else None,
        "device_actions_at": row["assistant_device_actions_at"] if row else None,
    }


async def device_actions_allowed(session: AsyncSession) -> bool:
    return (await load(session))["device_actions"]


async def set_device_actions(session: AsyncSession, allowed: bool, actor: str) -> None:
    """Upsert the single row. The caller owns the transaction and the audit."""
    await session.execute(text("""
        INSERT INTO instance_setting (id, assistant_device_actions,
                                      assistant_device_actions_by,
                                      assistant_device_actions_at)
        VALUES (1, :on, :actor, now())
        ON CONFLICT (id) DO UPDATE
           SET assistant_device_actions = EXCLUDED.assistant_device_actions,
               assistant_device_actions_by = EXCLUDED.assistant_device_actions_by,
               assistant_device_actions_at = EXCLUDED.assistant_device_actions_at
    """), {"on": allowed, "actor": actor})
