"""What the assistant may PROPOSE: three low-risk actions, and nothing it may do.

A model here cannot acknowledge an alarm, open a ticket or write a note. It
can ask for one of those to be put in front of the operator, and that is all
these tools do: each writes a proposal row and returns its id. The operator
sees a card. Their click confirms it, and the confirmation runs the page's
own handler as that person (`api/v1/assistant.py`). No code path leads from
a tool call to a changed alarm (docs/41 section 6).

So the things a model could be talked into are bounded by what a proposal
is: a suggestion its owner can read, edit where that makes sense, and
refuse. Text planted in a device name can at worst produce a card nobody
asked for.

Three change a record, are already buttons on the page, and are reversible
or harmless:

  acknowledge    one alarm, the one named or the incident's own
  create_ticket  for one alarm, through the ticketing integration
  closing_note   the incident's closing note, as a draft to edit

A fourth changes a machine, and is offered only when an administrator has
turned it on (docs/41 phase 4):

  device_action  switch one PDU outlet, or restart or power one server - the
                 same actions the device page has, with the same preview of
                 what goes dark, the same role, the device's name typed by
                 the person confirming, and a wait between actions on one
                 device.

One alarm at a time. There is no "all" form of any of these, on purpose: a
sentence must not be able to acknowledge four hundred alarms.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant import summary as summ
from app.assistant import tools
from app.assistant.tools import Scope, Tool
from app.repositories import actions as device_action_repo
from app.repositories import integrations as integrations_repo
from app.services import device_actions as device_svc

#: How long a card can be confirmed. Long enough to read it; short enough
#: that it is about the incident as it was when it was proposed.
EXPIRES_MIN = 10
#: Proposals waiting in one conversation. More than this is a model stuck
#: in a loop, not an operator's request.
MAX_WAITING = 4
MAX_NOTE = 2000

KINDS = ("acknowledge", "create_ticket", "closing_note", "device_action")

#: How long after any action on a device before the assistant will propose,
#: or a card will run, another. Equipment that was just switched is still
#: settling, and its readings are not yet a reason to switch it again.
COOLDOWN_S = 300

#: The button on the card, and the lowest role that may press it - the same
#: role the page's own button needs.
BUTTON = {"acknowledge": "Acknowledge", "create_ticket": "Create ticket",
          "closing_note": "Save closing note"}
ROLE = {"acknowledge": "operator", "create_ticket": "operator", "closing_note": "operator"}

_COLS = """id::text AS id, conversation_id::text AS conversation_id, message_id,
           incident_id::text AS incident_id, username, kind, alarm_id::text AS alarm_id,
           label, payload, state, detail, result, created_at, expires_at, decided_at"""


def ref(proposal_id: str) -> str:
    """A proposal's citation id."""
    return f"P-{str(proposal_id)[:8]}"


def public(row: dict[str, Any]) -> dict[str, Any]:
    """A proposal as the card shows it."""
    payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
    result = row["result"]
    if isinstance(result, str):
        result = json.loads(result)
    return {
        "id": row["id"], "ref": ref(row["id"]), "kind": row["kind"],
        "label": row["label"], "button": _button(row["kind"], payload),
        # An equipment action: which device, what, and whether the person
        # confirming must type its name. What it takes down is asked of the
        # platform when the card is drawn, so it is current.
        "device_id": payload.get("device_id"), "device_name": payload.get("device_name"),
        "action": payload.get("action"), "outlet": payload.get("outlet"),
        "needs_name": bool(payload.get("needs_name")), "effect": payload.get("effect"),
        "alarm_id": row["alarm_id"],
        # Only the closing note has text of its own, and it can be edited.
        "note": payload.get("note"),
        "state": shown_state(row, datetime.now(UTC)), "detail": row["detail"],
        "result": result,
        "created_at": row["created_at"], "expires_at": row["expires_at"],
        "decided_at": row["decided_at"],
    }


def _button(kind: str, payload: dict[str, Any]) -> str:
    if kind == "device_action":
        act = device_svc.ACTIONS.get(payload.get("action") or "")
        return act.label if act else "Run"
    return BUTTON[kind]


async def _waiting(scope: Scope) -> list[dict[str, Any]]:
    rows = (await scope.session.execute(text(f"""
        SELECT {_COLS} FROM ai_action_proposal
         WHERE conversation_id = CAST(:conv AS uuid) AND state = 'proposed'
           AND expires_at > now()
    """), {"conv": scope.conversation_id})).mappings().all()
    return [dict(r) for r in rows]


async def _propose(scope: Scope, kind: str, label: str, *, alarm_id: str | None,
                   payload: dict[str, Any]) -> dict[str, Any]:
    """Write one proposal, or hand back the one already waiting for the same
    thing - a model that asks twice gets one card."""
    if scope.conversation_id is None:
        return {"error": "actions can only be proposed inside a conversation"}
    waiting = await _waiting(scope)
    for w in waiting:
        same = w["kind"] == kind and w["alarm_id"] == alarm_id and kind != "closing_note"
        if kind == "device_action":
            theirs = w["payload"] if isinstance(w["payload"], dict) else json.loads(w["payload"])
            same = same and all(theirs.get(k) == payload.get(k)
                                for k in ("device_id", "action", "outlet"))
        if same:
            return _proposed(w, again=True)
    if len(waiting) >= MAX_WAITING:
        return {"error": "there are already several proposals waiting for the operator; "
                         "let them decide those first"}
    inc = await scope.incident()
    row = (await scope.session.execute(text(f"""
        INSERT INTO ai_action_proposal (conversation_id, incident_id, username, kind,
                                        alarm_id, label, payload, expires_at)
        VALUES (CAST(:conv AS uuid), CAST(:inc AS uuid), :user, :kind,
                CAST(:alarm AS uuid), :label, CAST(:payload AS jsonb),
                now() + make_interval(mins => :mins))
        RETURNING {_COLS}
    """), {"conv": scope.conversation_id, "inc": inc["id"], "user": scope.username,
           "kind": kind, "alarm": alarm_id, "label": label,
           "payload": json.dumps(payload), "mins": EXPIRES_MIN})).mappings().one()
    scope.proposed.append(row["id"])
    return _proposed(dict(row))


def _proposed(row: dict[str, Any], *, again: bool = False) -> dict[str, Any]:
    return {
        "id": ref(row["id"]), "proposed": row["label"],
        "state": "waiting for the operator to confirm it on the card",
        "already_waiting": again or None,
        "say": "Tell the operator you have put it in front of them and that nothing "
               "happens until they confirm. Never say it was done.",
    }


def _alarm(inc: dict[str, Any], given: str | None, default_id: str | None) -> dict[str, Any] | None:
    if given:
        return tools._find_alarm(inc, given)
    if default_id:
        return next((a for a in inc.get("alarms") or [] if a["id"] == default_id), None) \
            or {"id": default_id, "device_name": inc.get("root_device_name"),
                "alarm_type": "cascade_incident", "state": None}
    return None


def _name(a: dict[str, Any]) -> str:
    kind = str(a.get("alarm_type") or "").replace("_", " ")
    return f"{summ.clip(a.get('device_name'), 60)}: {kind}"


async def _acknowledge(scope: Scope, args: dict[str, Any]) -> dict[str, Any]:
    inc = await scope.incident()
    ack = inc.get("ack") or {}
    a = _alarm(inc, args.get("alarm"), ack.get("alarm_id"))
    if a is None:
        return {"error": "that alarm is not part of this incident" if args.get("alarm")
                else "this incident has no alarm of its own to acknowledge; name one"}
    state = ack.get("state") if a["id"] == ack.get("alarm_id") else a.get("state")
    if state == "CLEARED":
        return {"error": "that alarm has already cleared; there is nothing to acknowledge"}
    if state == "ACKNOWLEDGED":
        return {"error": "that alarm is already acknowledged"}
    note = summ.clip(args.get("note"), 300) or None
    whole = a["id"] == ack.get("alarm_id")
    label = ("Acknowledge this incident" if whole else f"Acknowledge {_name(a)}")
    return await _propose(scope, "acknowledge", label, alarm_id=a["id"],
                          payload={"note": note} if note else {})


async def _ticket(scope: Scope, args: dict[str, Any]) -> dict[str, Any]:
    inc = await scope.incident()
    a = _alarm(inc, args.get("alarm"), inc.get("root_alarm_id"))
    if a is None:
        return {"error": "that alarm is not part of this incident" if args.get("alarm")
                else "this incident has no cause alarm to raise a ticket for; name one"}
    active = await integrations_repo.active(scope.session)
    if not active:
        return {"error": "no ticketing integration is turned on, so a ticket cannot be "
                         "opened from here. An admin sets one up in Settings > Ticketing"}
    return await _propose(
        scope, "create_ticket",
        f"Open a ticket for {_name(a)} in {summ.clip(active[0].get('name'), 60)}",
        alarm_id=a["id"], payload={})


async def _note(scope: Scope, args: dict[str, Any]) -> dict[str, Any]:
    note = " ".join(str(args.get("note") or "").split())
    if len(note) < 10:
        return {"error": "write the note itself: what the cause was and what was done"}
    if len(note) > MAX_NOTE:
        return {"error": f"the note is longer than {MAX_NOTE} characters"}
    # The note is the operator's record, in their words once they have edited
    # it: brackets citing the assistant's sources do not belong in it.
    return await _propose(scope, "closing_note", "Save this as the incident's closing note",
                          alarm_id=None, payload={"note": note})


async def recently_acted(session: AsyncSession, device_id: str, now: Any) -> int | None:
    """Seconds since the last action on this device, when that is inside the
    cool-down; None when another may go ahead."""
    recent = await device_action_repo.recent_actions(session, device_id, 1)
    if not recent or recent[0]["created_at"] is None:
        return None
    since = int((now - recent[0]["created_at"]).total_seconds())
    return since if since < COOLDOWN_S else None


async def _device_action(scope: Scope, args: dict[str, Any]) -> dict[str, Any]:
    if not scope.device_actions:
        return {"error": "actions on equipment are not turned on for the assistant"}
    inc = await scope.incident()
    device_id = tools._find_device(inc, args["device"])
    if device_id is None:
        return {"error": "that device is not part of this incident. Use the exact "
                         "name from an alarm, or its D- id"}
    act = device_svc.ACTIONS.get(args["action"])
    if act is None:
        return {"error": f"there is no action called {summ.clip(args['action'], 40)}. "
                         f"The actions are: {', '.join(device_svc.ACTIONS)}"}
    if not device_svc.allowed(scope.role, act):
        # Never a card the reader cannot press.
        return {"error": f"{act.label.lower()} needs {act.role} access, which the "
                         "person asking does not have. An administrator can do it "
                         "from the device's page"}
    outlet = args.get("outlet")
    if act.kind == "outlet" and outlet is None:
        return {"error": "say which outlet, by its number"}
    try:
        pv = await device_svc.preview(scope.session, device_id, act.id, outlet, scope.role)
    except device_svc.ActionError as exc:
        return {"error": str(exc)}
    since = await recently_acted(scope.session, device_id, scope.now)
    if since is not None:
        ago = "less than a minute ago" if since < 60 else f"{since // 60} min ago"
        return {"error": f"an action was run on this device {ago}. "
                         f"Wait {max(1, (COOLDOWN_S - since + 59) // 60)} min before another"}
    name = pv["confirm_name"]
    where = f"outlet {outlet} on {name}" if act.kind == "outlet" else name
    out = await _propose(scope, "device_action", f"{act.label}: {summ.clip(where, 90)}",
                         alarm_id=None,
                         payload={"device_id": device_id, "device_name": name,
                                  "action": act.id, "outlet": outlet,
                                  "needs_name": bool(act.confirm), "effect": act.effect})
    if "error" not in out:
        # So the model can tell the operator what it will do, in the
        # platform's words and not its own guess.
        out["what_it_does"] = act.effect
        out["goes_dark"] = [d["name"] for d in pv.get("dark") or []]
        out["loses_redundancy"] = [d["name"] for d in pv.get("degraded") or []]
        if pv.get("note"):
            out["note"] = pv["note"]
    return out


_REF = {"type": "string", "maxLength": 60,
        "description": "The alarm's id, e.g. A-0f040aa7."}

ACTIONS: dict[str, Tool] = {t.name: t for t in (
    Tool("propose_acknowledge",
         "Put an Acknowledge card in front of the operator. Use only when the operator "
         "asks to acknowledge. One alarm: the one named, or with no alarm the incident "
         "itself. It does nothing until they confirm.",
         {"alarm": _REF,
          "note": {"type": "string", "maxLength": 300,
                   "description": "An optional note for the acknowledgement."}},
         _acknowledge),
    Tool("propose_ticket",
         "Put a Create ticket card in front of the operator. Use only when the operator "
         "asks for a ticket. One alarm: the one named, or with none the incident's cause. "
         "The ticket's text is written by the platform, not by you. It does nothing until "
         "they confirm.",
         {"alarm": _REF}, _ticket),
    Tool("propose_closing_note",
         "Put a draft closing note in front of the operator to edit and save. Use only "
         "when the operator asks for one. Write the note itself, plainly, from the "
         "incident data: the cause, what it affected, what ended it. No ids in "
         "brackets. It does nothing until they confirm.",
         {"note": {"type": "string", "maxLength": MAX_NOTE,
                   "description": "The note, in plain sentences."}},
         _note, required=("note",)),
)}


#: Offered only when an administrator has turned equipment actions on.
DEVICE_ACTION = Tool(
    "propose_device_action",
    "Put a card in front of the operator to act on ONE device of this incident: "
    "switch a PDU outlet (outlet_on, outlet_off, outlet_cycle) or a server's power "
    "(power_on, graceful_shutdown, graceful_restart, force_restart, power_cycle, "
    "force_off). Use only when the operator asks for that action on that device. "
    "The result says what it would take down: tell the operator that, in those "
    "words. It does nothing until they confirm, and they must type the device's name.",
    {"device": {"type": "string", "maxLength": 120,
                "description": "The exact device name, or its D- id."},
     "action": {"type": "string", "enum": list(device_svc.ACTIONS)},
     "outlet": {"type": "integer", "minimum": 1, "maximum": 999,
                "description": "The outlet number, for an outlet action."}},
    _device_action, required=("device", "action"))


def available(scope: Scope) -> dict[str, Tool]:
    """What this conversation's model may propose."""
    if scope.conversation_id is None:
        return {}
    return {**ACTIONS, DEVICE_ACTION.name: DEVICE_ACTION} if scope.device_actions else ACTIONS


def specs(scope: Scope | None = None) -> list[dict[str, Any]]:
    offered = available(scope) if scope is not None else ACTIONS
    return [{**t.spec(), "risk": "equipment" if t is DEVICE_ACTION else "proposes"}
            for t in offered.values()]


async def call(scope: Scope, name: str, args: Any) -> dict[str, Any]:
    """Run one proposing tool. Never raises into the conversation."""
    tool = available(scope).get(name)
    if tool is None:
        # Not offered here: no conversation to carry a card, or a kind an
        # administrator has not turned on. The model cannot reach it by name.
        if scope.conversation_id is None:
            return {"error": "an action can only be proposed inside a conversation"}
        return {"error": "that action is not turned on for the assistant"}
    problem = tools._check(tool, args)
    if problem:
        return {"error": problem}
    try:
        return await tool.handler(scope, args)
    except tools.NotInScopeError as exc:
        return {"error": str(exc)}


# ----------------------------------------------------- the life of a proposal

async def attach(session: AsyncSession, proposal_ids: list[str], message_id: int) -> None:
    """Tie this turn's proposals to the answer that carries them."""
    if proposal_ids:
        await session.execute(text("""
            UPDATE ai_action_proposal SET message_id = :mid
             WHERE id = ANY(CAST(:ids AS uuid[]))
        """), {"mid": message_id, "ids": proposal_ids})


async def withdraw(session: AsyncSession, proposal_ids: list[str]) -> None:
    """A proposal whose answer was never shown is not left waiting unseen."""
    if proposal_ids:
        await session.execute(text("""
            UPDATE ai_action_proposal SET state = 'withdrawn', decided_at = now()
             WHERE id = ANY(CAST(:ids AS uuid[])) AND state = 'proposed'
        """), {"ids": proposal_ids})


async def for_conversation(session: AsyncSession, conversation_id: str) -> list[dict[str, Any]]:
    """Every proposal an answer in this conversation carries. One that ran
    out of time reads as expired, whatever its row still says."""
    rows = (await session.execute(text(f"""
        SELECT {_COLS} FROM ai_action_proposal
         WHERE conversation_id = CAST(:conv AS uuid) AND message_id IS NOT NULL
           AND state <> 'withdrawn'
         ORDER BY created_at
    """), {"conv": conversation_id})).mappings().all()
    out = []
    for r in rows:
        row = dict(r)
        out.append({**public(row), "message_id": row["message_id"]})
    return out


async def claim(session: AsyncSession, proposal_id: str, username: str) -> dict[str, Any] | None:
    """Take a proposal to act on it: once, by its owner, before it expires.
    All three are in the one UPDATE, so two clicks cannot both win."""
    row = (await session.execute(text(f"""
        UPDATE ai_action_proposal
           SET state = 'in_progress', decided_at = now()
         WHERE id = CAST(:id AS uuid) AND username = :user AND state = 'proposed'
           AND expires_at > now()
        RETURNING {_COLS}
    """), {"id": proposal_id, "user": username})).mappings().first()
    return dict(row) if row else None


async def get(session: AsyncSession, proposal_id: str, username: str) -> dict[str, Any] | None:
    row = (await session.execute(text(f"""
        SELECT {_COLS} FROM ai_action_proposal
         WHERE id = CAST(:id AS uuid) AND username = :user
    """), {"id": proposal_id, "user": username})).mappings().first()
    return dict(row) if row else None


async def finish(session: AsyncSession, proposal_id: str, state: str, *,
                 detail: str | None = None, result: dict[str, Any] | None = None,
                 note: str | None = None) -> dict[str, Any]:
    row = (await session.execute(text(f"""
        UPDATE ai_action_proposal
           SET state = :state, detail = :detail, result = CAST(:result AS jsonb),
               payload = CASE WHEN CAST(:note AS text) IS NULL THEN payload
                              ELSE jsonb_set(payload, '{{note}}', to_jsonb(CAST(:note AS text)))
                         END,
               decided_at = now()
         WHERE id = CAST(:id AS uuid)
        RETURNING {_COLS}
    """), {"id": proposal_id, "state": state, "detail": detail,
           "result": json.dumps(result, default=str) if result is not None else None,
           "note": note})).mappings().one()
    return dict(row)


async def dismiss(session: AsyncSession, proposal_id: str, username: str) -> dict[str, Any] | None:
    row = (await session.execute(text(f"""
        UPDATE ai_action_proposal SET state = 'dismissed', decided_at = now()
         WHERE id = CAST(:id AS uuid) AND username = :user AND state = 'proposed'
        RETURNING {_COLS}
    """), {"id": proposal_id, "user": username})).mappings().first()
    return dict(row) if row else None


def shown_state(row: dict[str, Any], now: Any) -> str:
    """The state a card shows: a proposal nobody confirmed in time is expired."""
    if row["state"] == "proposed" and row["expires_at"] is not None and row["expires_at"] <= now:
        return "expired"
    return row["state"]
