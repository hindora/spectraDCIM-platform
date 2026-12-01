"""Settings > AI providers: which language model the assistant uses (docs/41 §4).

Every change is admin-only and audited. The API key is write-only: it goes
in, and only "saved" and its last four characters ever come back out.

One provider is in use at a time, and only one whose current settings have
passed a connection test. None in use means the assistant is off, which is
how an install starts and what `/settings/llm/status` tells every page.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import audit
from app.core.security import Principal, current_principal, require_role
from app.db.session import get_session
from app.llm import client as llm_client
from app.llm import providers as store

router = APIRouter(prefix="/settings/llm", tags=["ai-providers"])


def _bad(message: str, code: int = 422) -> HTTPException:
    return HTTPException(code, {"message": message})


async def _must_get(session: AsyncSession, provider_id: str, *,
                    with_key: bool = False) -> store.Provider:
    try:
        uuid.UUID(provider_id)
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "provider not found") from None
    p = await store.get(session, provider_id, with_key=with_key)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "provider not found")
    return p


async def _audit(session: AsyncSession, request: Request, principal: Principal,
                 action: str, target_id: str | None, *, before: Any = None,
                 after: Any = None, outcome: str = "ok") -> None:
    ip, agent = audit.client_of(request)
    # Public views only: neither side of an audit row ever carries a key.
    await audit.record(session, actor=principal.username, action=action,
                       target_type="llm_provider", target_id=target_id,
                       before=before, after=after, ip=ip, user_agent=agent,
                       outcome=outcome)


# ------------------------------------------------------------------ status

@router.get("/status", summary="Whether the assistant is on, and what it uses")
async def get_status(
    session: AsyncSession = Depends(get_session),
    _: Principal = Depends(current_principal),
) -> dict[str, Any]:
    """For every signed-in user: a page decides from this whether to offer
    the assistant, and says where a question would be sent. No address and
    nothing about the key."""
    p = await store.active(session)
    if p is None:
        return {"enabled": False}
    view = p.public()
    return {"enabled": True, "name": view["name"], "kind": view["kind"],
            "kind_label": view["kind_label"], "recipient": view["recipient"],
            "model": view["model"], "leaves_site": view["leaves_site"]}


@router.get("/kinds", summary="The provider types that can be configured")
async def get_kinds(_: Principal = Depends(require_role("admin"))) -> dict[str, Any]:
    return {"kinds": store.catalogue(),
            "limits": {"timeout_s": list(store.TIMEOUT_RANGE),
                       "default_timeout_s": store.DEFAULT_TIMEOUT_S}}


# --------------------------------------------------------------- providers

@router.get("/providers", summary="Every configured provider (admin)")
async def list_providers(
    session: AsyncSession = Depends(get_session),
    _: Principal = Depends(require_role("admin")),
) -> dict[str, Any]:
    return {"providers": [p.public() for p in await store.list_all(session)]}


@router.post("/providers", status_code=201, summary="Add a provider (admin)")
async def create_provider(
    body: dict[str, Any],
    request: Request,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_role("admin")),
) -> dict[str, Any]:
    try:
        p = store.clean(body, store.Provider())
    except store.ProviderError as exc:
        raise _bad(str(exc)) from exc
    if await store.name_taken(session, p.name, except_id=None):
        raise _bad(f"there is already a provider called {p.name}",
                   status.HTTP_409_CONFLICT)
    new_id = await store.insert(session, p, principal.username)
    saved = await store.get(session, new_id)
    assert saved is not None
    await _audit(session, request, principal, "settings.llm.create", new_id,
                 after=saved.public())
    await session.commit()
    return saved.public()


@router.patch("/providers/{provider_id}", summary="Change a provider (admin)")
async def update_provider(
    provider_id: str,
    body: dict[str, Any],
    request: Request,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_role("admin")),
) -> dict[str, Any]:
    current = await _must_get(session, provider_id, with_key=True)
    try:
        p = store.clean(body, current)
    except store.ProviderError as exc:
        raise _bad(str(exc)) from exc
    if await store.name_taken(session, p.name, except_id=provider_id):
        raise _bad(f"there is already a provider called {p.name}",
                   status.HTTP_409_CONFLICT)
    retest = store.retest_needed(current, p, body)
    await store.update(session, p, principal.username,
                       key_changed="api_key" in body, retest=retest)
    saved = await _must_get(session, provider_id)
    await _audit(session, request, principal, "settings.llm.update", provider_id,
                 before=current.public(), after=saved.public())
    await session.commit()
    return {**saved.public(),
            # What the form says next: a save that changed what was tested
            # needs a new test, and one that took a provider out of use says so.
            "retest_needed": retest,
            "taken_out_of_use": retest and current.is_active}


@router.delete("/providers/{provider_id}", status_code=204,
               summary="Delete a provider (admin)")
async def delete_provider(
    provider_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_role("admin")),
) -> None:
    current = await _must_get(session, provider_id)
    if current.is_active:
        # Deleting the provider in use would switch the assistant off as a
        # side effect of tidying a list. Turning it off is its own action.
        raise _bad("this provider is in use; turn the assistant off or put "
                   "another provider in use first", status.HTTP_409_CONFLICT)
    await store.delete(session, provider_id)
    await _audit(session, request, principal, "settings.llm.delete", provider_id,
                 before=current.public())
    await session.commit()


# -------------------------------------------------------------- test, list

@router.post("/providers/{provider_id}/test",
             summary="Send one small request to the saved provider (admin)")
async def test_provider(
    provider_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_role("admin")),
) -> dict[str, Any]:
    """Always 200: a failed test is an answer, not an error. The result is
    stored on the provider, which is what lets it be put in use."""
    p = await _must_get(session, provider_id, with_key=True)
    result = await llm_client.probe(p)
    await store.record_test(session, provider_id, ok=result.ok, detail=result.detail,
                            ms=result.ms, actor=principal.username)
    await _audit(session, request, principal, "settings.llm.test", provider_id,
                 after={"ok": result.ok, "ms": result.ms, "detail": result.detail,
                        "model": p.model},
                 outcome="ok" if result.ok else "failed")
    await session.commit()
    return {"ok": result.ok, "detail": result.detail, "ms": result.ms,
            "provider": (await _must_get(session, provider_id)).public()}


@router.post("/models",
             summary="The models a provider offers, for a form being filled in (admin)")
async def provider_models(
    body: dict[str, Any],
    session: AsyncSession = Depends(get_session),
    _: Principal = Depends(require_role("admin")),
) -> dict[str, Any]:
    """What fills the model field: asked of the provider as soon as the form
    has enough to reach it, saved or not.

    The body is the form's kind, address and key. With `provider_id`, an
    empty key means the saved one - the key field of an edit is empty unless
    it is being replaced. A POST because the key travels in the body, never
    in a URL. Nothing is stored and nothing is audited: it reads a list.
    """
    current = store.Provider()
    if body.get("provider_id"):
        current = await _must_get(session, str(body["provider_id"]), with_key=True)
    try:
        draft = store.clean_connection(body, current)
    except store.ProviderError as exc:
        raise _bad(str(exc)) from exc
    try:
        return {"models": await llm_client.list_models(draft)}
    except llm_client.ProviderUnavailableError as exc:
        raise _bad(str(exc), status.HTTP_502_BAD_GATEWAY) from exc


# ---------------------------------------------------------------- in use

@router.post("/providers/{provider_id}/activate",
             summary="Put this provider in use (admin)")
async def activate_provider(
    provider_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_role("admin")),
) -> dict[str, Any]:
    p = await _must_get(session, provider_id)
    if not p.tested_ok:
        # Tested means THESE settings answered: a save that changes the
        # address, model or key clears it (providers.update).
        raise _bad("test this provider first; only one that has passed its "
                   "test can be put in use", status.HTTP_409_CONFLICT)
    before = await store.active(session)
    await store.set_active(session, provider_id)
    await _audit(session, request, principal, "settings.llm.activate", provider_id,
                 before={"in_use": before.name if before else None},
                 after={"in_use": p.name, "model": p.model,
                        "leaves_site": p.leaves_site})
    await session.commit()
    return (await _must_get(session, provider_id)).public()


@router.post("/deactivate", summary="Turn the assistant off (admin)")
async def deactivate(
    request: Request,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_role("admin")),
) -> dict[str, Any]:
    before = await store.active(session)
    await store.set_active(session, None)
    await _audit(session, request, principal, "settings.llm.deactivate",
                 before.id if before else None,
                 before={"in_use": before.name if before else None},
                 after={"in_use": None})
    await session.commit()
    return {"enabled": False}
