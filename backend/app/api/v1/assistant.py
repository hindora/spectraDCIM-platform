"""The assistant's read side (docs/41 section 5): what a model is shown about
an incident, and what it may look up.

No model is called from here yet. These routes exist so the summary and the
lookups can be read and checked on their own - by a person, by a test, and
later by the page's "sources" list, which shows exactly what the model saw.

Operator and above: the same people who may act on an incident. Every route
reads; nothing here changes an alarm, a device or a ticket.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.anomalies import get_redis
from app.assistant import summary as summ
from app.assistant import tools
from app.core.security import Principal, require_role
from app.db.session import get_session

router = APIRouter(prefix="/assistant", tags=["assistant"])


def _scope(incident_id: str, session: AsyncSession, principal: Principal,
           redis: Redis) -> tools.Scope:
    # The id comes from the browser, so it is checked here and the incident is
    # read here: nothing a page sends is taken as context on its word.
    try:
        uuid.UUID(incident_id)
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "incident not found") from None
    return tools.Scope(session=session, incident_id=incident_id,
                       username=principal.username, role=principal.role, redis=redis)


@router.get("/tools", summary="The lookups the assistant may make")
async def list_tools(_: Principal = Depends(require_role("operator"))) -> dict[str, Any]:
    return {"tools": tools.specs()}


@router.get("/incidents/{incident_id}/summary",
            summary="The incident as the assistant is shown it")
async def incident_summary(
    incident_id: str,
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
    principal: Principal = Depends(require_role("operator")),
) -> dict[str, Any]:
    scope = _scope(incident_id, session, principal, redis)
    result = await tools.call(scope, "get_incident_summary", {})
    if "error" in result:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "incident not found")
    return jsonable_encoder({"summary": result, "ids": sorted(summ.ids_of(result)),
                             "bytes": summ.size(result), "max_bytes": summ.MAX_BYTES})


class Lookup(BaseModel):
    model_config = {"extra": "forbid"}
    tool: str = Field(max_length=60)
    args: dict[str, Any] = Field(default_factory=dict)


@router.post("/incidents/{incident_id}/lookup",
             summary="Run one of the assistant's lookups against this incident")
async def lookup(
    incident_id: str,
    body: Lookup,
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
    principal: Principal = Depends(require_role("operator")),
) -> dict[str, Any]:
    """Always 200 for a known incident: a lookup that cannot answer says why
    under `error`, exactly as the model would be told."""
    scope = _scope(incident_id, session, principal, redis)
    try:
        await scope.incident()
    except tools.NotInScopeError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "incident not found") from None
    return jsonable_encoder({"tool": body.tool,
                             "result": await tools.call(scope, body.tool, body.args)})
