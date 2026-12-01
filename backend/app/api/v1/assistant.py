"""The assistant (docs/41 section 5): what a model is shown about an
incident, what it may look up, and the conversation an operator has with it.

Operator and above: the same people who may act on an incident. Nothing here
changes an alarm, a device or a ticket - a conversation is the only thing
written, and it is its owner's alone.

The summary and lookup routes call no model. They exist so what the model is
shown can be read and checked on its own - by a person, by a test, and by the
page's "sources" list.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import alarms as alarms_api
from app.api.v1 import anomalies as anomalies_api
from app.api.v1 import device_actions as device_actions_api
from app.api.v1 import integrations as integrations_api
from app.api.v1.anomalies import get_redis
from app.assistant import actions, loop, store, tools
from app.assistant import settings as assistant_settings
from app.assistant import summary as summ
from app.core import audit
from app.core.logging import get_logger
from app.core.security import Principal, require_role
from app.db.session import get_session
from app.llm import providers as llm_providers

router = APIRouter(prefix="/assistant", tags=["assistant"])
log = get_logger("api.assistant")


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
    tz: str | None = None,
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
    principal: Principal = Depends(require_role("operator")),
) -> dict[str, Any]:
    scope = _scope(incident_id, session, principal, redis)
    scope.tz = tz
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


# ------------------------------------------------------------- conversation

#: Questions one person may ask in a window. A question is a paid request to
#: somebody else's service, and the API has no rate limiting of its own.
ASK_LIMIT = 20
ASK_WINDOW_S = 600
#: One question at a time per conversation: the second would be answered
#: against a history the first is still writing.
BUSY_S = 180


def _off() -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT,
                         {"message": "The assistant is off. An admin turns it on in "
                                     "Settings > AI providers.", "code": "assistant_off"})


def _public(conv: dict[str, Any], messages: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": conv["id"], "incident_id": conv["incident_id"],
        "model": conv["model"], "provider": conv["provider_name"],
        "leaves_site": conv["leaves_site"],
        "questions": conv["questions"], "max_questions": store.MAX_QUESTIONS,
        "full": conv["questions"] >= store.MAX_QUESTIONS,
        "closed": conv["closed_at"] is not None,
        "messages": messages,
    }


class Start(BaseModel):
    model_config = {"extra": "forbid"}
    incident_id: str
    #: Close the open conversation and begin a new one.
    fresh: bool = False


@router.post("/conversations", summary="Your conversation about an incident")
async def start_conversation(
    body: Start,
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
    principal: Principal = Depends(require_role("operator")),
) -> dict[str, Any]:
    """The caller's open conversation about this incident, started if there
    is none. No model is called."""
    provider = await llm_providers.active(session)
    if provider is None:
        raise _off()
    scope = _scope(body.incident_id, session, principal, redis)
    try:
        await scope.incident()
    except tools.NotInScopeError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "incident not found") from None
    conv = await store.open_for(session, body.incident_id, principal.username, provider,
                                fresh=body.fresh)
    messages = await store.shown(session, conv["id"])
    await session.commit()
    return jsonable_encoder(_public(conv, messages))


async def _mine(session: AsyncSession, conversation_id: str,
                principal: Principal) -> dict[str, Any]:
    """A conversation, only if it is the caller's. Somebody else's is not
    found - the same answer as one that does not exist."""
    try:
        uuid.UUID(conversation_id)
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found") from None
    conv = await store.get(session, conversation_id, principal.username)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return conv


@router.get("/conversations/{conversation_id}", summary="One of your conversations")
async def get_conversation(
    conversation_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_role("operator")),
) -> dict[str, Any]:
    conv = await _mine(session, conversation_id, principal)
    return jsonable_encoder(_public(conv, await store.shown(session, conv["id"])))


class Ask(BaseModel):
    model_config = {"extra": "forbid"}
    text: str = Field(min_length=1, max_length=2000)
    #: The browser's time zone (an IANA name), so times in the answer read
    #: as the times on the page do. Anything that is not a zone means UTC.
    tz: str | None = Field(None, max_length=64)


@router.post("/conversations/{conversation_id}/messages", summary="Ask a question")
async def ask(
    conversation_id: str,
    body: Ask,
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
    principal: Principal = Depends(require_role("operator")),
) -> dict[str, Any]:
    """Ask the assistant one question about the conversation's incident.

    Always 200 once the question is accepted: an answer that was rejected,
    declined or could not be had is still an answer, with its `status`.
    """
    question = " ".join(body.text.split())
    if not question:
        raise HTTPException(422, {"message": "Type a question."})
    conv = await _mine(session, conversation_id, principal)
    if conv["closed_at"] is not None or conv["questions"] >= store.MAX_QUESTIONS:
        raise HTTPException(status.HTTP_409_CONFLICT, {
            "message": "This conversation is full. Start a new one.",
            "code": "conversation_full"})
    provider = await llm_providers.active(session, with_key=True)
    if provider is None:
        raise _off()
    if provider.kind != conv["provider_kind"]:
        raise HTTPException(status.HTTP_409_CONFLICT, {
            "message": "The assistant's settings have changed. Start a new conversation.",
            "code": "conversation_full"})

    # A count per person per window, and one question at a time.
    used_key = f"dcim:assistant:asked:{principal.username}"
    used = await redis.incr(used_key)
    if used == 1:
        await redis.expire(used_key, ASK_WINDOW_S)
    if used > ASK_LIMIT:
        wait = max(1, await redis.ttl(used_key))
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, {
            "message": "You have reached the limit for now. Try again in "
                       f"{(wait + 59) // 60} min.", "retry_after_s": wait})
    busy_key = f"dcim:assistant:busy:{conversation_id}"
    if not await redis.set(busy_key, "1", nx=True, ex=BUSY_S):
        raise HTTPException(status.HTTP_409_CONFLICT, {
            "message": "The assistant is still answering your last question.",
            "code": "busy"})
    try:
        scope = _scope(conv["incident_id"], session, principal, redis)
        scope.tz = body.tz
        scope.conversation_id = conversation_id
        scope.device_actions = await assistant_settings.device_actions_allowed(session)
        history = await store.history(session, conversation_id)
        try:
            reply = await loop.answer(scope, provider, history, question)
        except tools.NotInScopeError:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "incident not found") from None
        message_id = None
        log.info("assistant answered", status=reply.status, model=provider.model,
                 requests=reply.requests, model_ms=reply.model_ms, total_ms=reply.total_ms,
                 tokens_in=reply.tokens_in, tokens_out=reply.tokens_out,
                 lookups=len(reply.lookups))
        if reply.status == "unavailable":
            # Not stored, so it is logged: the second real question ever
            # asked came back "cannot reach its model" and nothing anywhere
            # said why (2026-12-01).
            log.warning("assistant model unavailable", provider=provider.name,
                        model=provider.model, reason=reply.detail,
                        conversation=conversation_id)
        if reply.status != "unavailable":
            # Nothing is kept of a question the model never received.
            message_id = await store.append(session, conversation_id, question, reply)
        if reply.status == "answered" and message_id is not None:
            await actions.attach(session, scope.proposed, message_id)
        else:
            # A card belongs to an answer the operator can read. One whose
            # answer was rejected or never arrived is not left waiting unseen.
            await actions.withdraw(session, scope.proposed)
        await session.commit()
        shown_cards = [p for p in await actions.for_conversation(session, conversation_id)
                       if p["message_id"] == message_id] if message_id else []
    finally:
        await redis.delete(busy_key)
    return jsonable_encoder({
        "id": message_id, "status": reply.status, "text": reply.text,
        # Why the model could not be reached, in the provider's own terms
        # ("the provider is limiting requests"). Already a sentence for a
        # person, and it never carries the key.
        "reason": reply.detail if reply.status == "unavailable" else None,
        "cited": reply.cited, "data_age_s": reply.data_age_s, "read_at": reply.read_at,
        "lookups": [{"tool": lk.tool, "ok": lk.ok, "ms": lk.ms, "ids": lk.ids}
                    for lk in reply.lookups],
        "proposals": [{k: v for k, v in p.items() if k != "message_id"}
                      for p in shown_cards],
        "requests": reply.requests, "model_ms": reply.model_ms,
        "total_ms": reply.total_ms,
        "tokens_in": reply.tokens_in, "tokens_out": reply.tokens_out,
        "questions": conv["questions"] + (0 if message_id is None else 1),
        "max_questions": store.MAX_QUESTIONS,
    })


class Feedback(BaseModel):
    model_config = {"extra": "forbid"}
    helpful: bool
    reason: str | None = Field(None, max_length=500)


@router.post("/messages/{message_id}/feedback", summary="Say whether an answer helped")
async def feedback(
    message_id: int,
    body: Feedback,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_role("operator")),
) -> dict[str, Any]:
    if not await store.set_feedback(session, message_id, principal.username,
                                    body.helpful, body.reason):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "answer not found")
    await session.commit()
    return {"ok": True}


@router.get("/usage", summary="What the assistant has used and how long it took (admin)")
async def usage(
    days: int = 7,
    session: AsyncSession = Depends(get_session),
    _: Principal = Depends(require_role("admin")),
) -> dict[str, Any]:
    """By day and answer by answer: requests, tokens, and the time the model
    took. Who asked is shown; what was asked is not - a conversation is its
    owner's, and this is a meter, not a transcript."""
    return jsonable_encoder(await store.usage(session, days=max(1, min(days, 90))))


# ---------------------------------------------------------------- proposals
#
# The only place an action the assistant suggested turns into an action. It
# is a person's click: their login, their role, and the page's own handler -
# the same function the page's own button calls, so the same checks, the same
# history row and the same audit row. Nothing here is reachable from a model.

def _why(exc: HTTPException) -> str:
    """A refusal from a handler, as one sentence."""
    d = exc.detail
    if isinstance(d, dict):
        d = d.get("message") or d.get("detail") or d.get("title") or str(d)
    text = str(d or "it was refused").strip()
    return text[:1].upper() + text[1:] + ("" if text.endswith((".", "!", "?")) else ".")


async def _proposal(session: AsyncSession, proposal_id: str,
                    principal: Principal) -> dict[str, Any]:
    try:
        uuid.UUID(proposal_id)
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "proposal not found") from None
    row = await actions.get(session, proposal_id, principal.username)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "proposal not found")
    return row


class Confirm(BaseModel):
    model_config = {"extra": "forbid"}
    #: The closing note as the operator left it after editing. Only read for
    #: a closing-note proposal.
    note: str | None = Field(None, max_length=actions.MAX_NOTE)
    #: The device's name, typed by the person confirming an equipment action.
    #: It is checked by the same code that checks it on the device's page.
    device_name: str | None = Field(None, max_length=200)


@router.post("/proposals/{proposal_id}/confirm",
             summary="Confirm an action the assistant proposed, and carry it out")
async def confirm_proposal(
    proposal_id: str,
    body: Confirm,
    request: Request,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_role("operator")),
) -> dict[str, Any]:
    """Carry out a proposal as the person confirming it.

    Always 200 once the proposal is theirs: an action that was refused comes
    back as a proposal in state `failed` with the reason, because that is
    what the card then says. It can be confirmed once.
    """
    existing = await _proposal(session, proposal_id, principal)
    # Off means off: an administrator who turns the assistant off also stops
    # what it had already suggested. The card is left as it was, so it can be
    # confirmed if the assistant is turned back on before it expires.
    if await llm_providers.active(session) is None:
        raise _off()
    claimed = await actions.claim(session, proposal_id, principal.username)
    if claimed is None:
        # Already decided, or out of time: say which, and change nothing.
        return jsonable_encoder({"proposal": actions.public(existing), "acted": False})
    await session.commit()

    kind, alarm_id = claimed["kind"], claimed["alarm_id"]
    payload = claimed["payload"] if isinstance(claimed["payload"], dict) else {}
    state, detail, result, note = "succeeded", None, None, None
    try:
        if kind == "acknowledge":
            result = await alarms_api.acknowledge(
                alarm_id, alarms_api.AckRequest(note=payload.get("note")),
                request, session, principal)
        elif kind == "create_ticket":
            result = await integrations_api.ticket_alarm(
                alarm_id, request, None, session, principal)
            # A ticket is queued, not created: it is on its way, and the card
            # says so until the alarm shows its number.
            state = "succeeded" if result.get("already") else "requested"
        elif kind == "device_action":
            # The switch and the wait are checked again here: a card can sit
            # for ten minutes, and either may have changed since it was made.
            if not await assistant_settings.device_actions_allowed(session):
                raise HTTPException(409, {"message": "actions on equipment through "
                                                     "the assistant are turned off"})
            if await actions.recently_acted(session, payload["device_id"],
                                            datetime.now(UTC)) is not None:
                raise HTTPException(409, {"message": "an action was run on this device "
                                                     "in the last few minutes; wait and "
                                                     "ask again"})
            result = await device_actions_api.run_action(
                payload["device_id"],
                device_actions_api.ActionBody(
                    action=payload["action"], outlet=payload.get("outlet"),
                    confirm=body.device_name,
                    reason=f"Suggested by the assistant; confirmed by {principal.username}"),
                request, session, principal)
            # Queued for the collector: the card then follows the command.
            state = "requested"
        else:
            note = " ".join((body.note if body.note is not None
                             else payload.get("note") or "").split())
            if len(note) < 3:
                raise HTTPException(422, {"message": "the closing note is empty"})
            result = await anomalies_api.put_incident_note(
                claimed["incident_id"], anomalies_api.ClosingNote(note=note),
                request, session, principal)
    except HTTPException as exc:
        await session.rollback()
        state, detail, result = "failed", _why(exc), None
    done = await actions.finish(session, proposal_id, state, detail=detail,
                                result=result, note=note)
    ip, agent = audit.client_of(request)
    await audit.record(session, actor=audit.actor_of(principal),
                       action="assistant.proposal.confirm", target_type="ai_action_proposal",
                       target_id=proposal_id, ip=ip, user_agent=agent,
                       before={"kind": kind, "label": claimed["label"], "alarm_id": alarm_id},
                       after={"state": state, "detail": detail},
                       outcome="ok" if state != "failed" else "failed")
    await session.commit()
    return jsonable_encoder({"proposal": actions.public(done), "acted": state != "failed"})


@router.post("/proposals/{proposal_id}/dismiss", summary="Say no to a proposed action")
async def dismiss_proposal(
    proposal_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_role("operator")),
) -> dict[str, Any]:
    existing = await _proposal(session, proposal_id, principal)
    done = await actions.dismiss(session, proposal_id, principal.username)
    await session.commit()
    return jsonable_encoder({"proposal": actions.public(done or existing)})


# ------------------------------------------------------------------ settings

@router.get("/settings", summary="What the assistant is allowed beyond answering")
async def get_settings_(
    session: AsyncSession = Depends(get_session),
    _: Principal = Depends(require_role("operator")),
) -> dict[str, Any]:
    return jsonable_encoder(await assistant_settings.load(session))


class Allow(BaseModel):
    model_config = {"extra": "forbid"}
    device_actions: bool


@router.put("/settings", summary="Allow or forbid equipment actions (admin)")
async def put_settings(
    body: Allow,
    request: Request,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_role("admin")),
) -> dict[str, Any]:
    """Whether the assistant may propose switching an outlet or a server's
    power. Off on every install. Turning it off takes effect at once: cards
    already on a page will refuse to run."""
    before = await assistant_settings.load(session)
    await assistant_settings.set_device_actions(session, body.device_actions,
                                                principal.username)
    ip, agent = audit.client_of(request)
    await audit.record(session, actor=audit.actor_of(principal),
                       action="assistant.settings.update", target_type="instance_setting",
                       target_id="1", ip=ip, user_agent=agent,
                       before={"device_actions": before["device_actions"]},
                       after={"device_actions": body.device_actions})
    await session.commit()
    return jsonable_encoder(await assistant_settings.load(session))
