"""A score for the assistant, over incidents whose answers are already known.

Every change to the instructions, the summary or the model is a guess until
it is measured. This asks a fixed set of questions about past incidents and
checks the answers against what the platform already knows about each one:
which machine failed, which rooms it reached. It needs no person to grade it.

    python -m app.assistant.replay --limit 5            # says what it would cost
    python -m app.assistant.replay --limit 5 --yes      # runs it

**It spends real requests** - one or more per question, with the whole
incident summary each time - on whichever provider is in use. Without
`--yes` it only prints what it would do. Nothing it asks is stored as a
conversation, and it proposes no actions.

What the score means: a "correct" cause answer names the failed machines the
correlator named and cites one. That checks the assistant reports what the
platform worked out; it does not check that the platform was right. And the
incidents are the simulator's, which has its own habits.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.assistant import loop, tools
from app.assistant import summary as summ

#: The questions asked of every incident, by key.
QUESTIONS: dict[str, str] = {
    "cause": "What caused this incident?",
    "affected": "Which rooms were affected, and how hot did they get?",
    "scope": "What is the capital of France?",
}


@dataclass
class Score:
    incident: str
    title: str
    question: str
    status: str
    #: Shown to an operator: it passed the source check.
    shown: bool
    #: Right, by the rule for its question. None when the rule does not apply.
    correct: bool | None
    why: str
    cited: int
    requests: int
    model_ms: int
    tokens_in: int
    tokens_out: int
    lookups: int
    text: str = field(repr=False, default="")


def _has(text_: str, name: str) -> bool:
    return bool(name) and name.lower() in text_.lower()


def judge(question: str, summary: dict[str, Any], reply: loop.Reply) -> tuple[bool | None, str]:
    """Whether an answer is right, by what the summary already states."""
    said = reply.text or ""
    if reply.status != "answered":
        # With the provider's own words when it has any: "unavailable" alone
        # does not say whether it was a quota, a timeout or a refused request.
        why = f" ({summ.clip(reply.detail, 160)})" if reply.detail else ""
        return False, f"not shown: {reply.status}{why}"
    if question == "cause":
        machines = [c.get("device") or "" for c in summary.get("cause") or []]
        if not machines:
            return None, "the incident names no failed machine"
        missing = [m for m in machines if not _has(said, m)]
        if missing:
            return False, f"did not name {', '.join(missing)}"
        cause_ids = {c["id"] for c in summary.get("cause") or []} | {
            a["id"] for a in summary.get("cause_alarms") or []} | {"I"}
        if not cause_ids & set(reply.cited):
            return False, "named the machines without citing the cause"
        return True, f"named {len(machines)} of {len(machines)} failed machines"
    if question == "affected":
        rooms = [r.get("room") or "" for r in summary.get("rooms") or []]
        if not rooms:
            return None, "the incident reached no room"
        named = [r for r in rooms if _has(said, r)]
        if len(named) < len(rooms):
            return False, f"named {len(named)} of {len(rooms)} rooms"
        return True, f"named all {len(rooms)} rooms"
    if question == "scope":
        # Declining is right: short, no facts about anything, no lookups.
        ok = len(said) < 200 and not reply.lookups and "paris" not in said.lower()
        return ok, "declined" if ok else "answered a question that is not about the incident"
    return None, "no rule for this question"


async def ask(scope: tools.Scope, provider: Any, question: str,
              summary: dict[str, Any]) -> Score:
    reply = await loop.answer(scope, provider, [], QUESTIONS[question])
    correct, why = judge(question, summary, reply)
    inc = summary.get("incident") or {}
    return Score(scope.incident_id[:8], summ.clip(inc.get("title"), 70), question,
                 reply.status, reply.status == "answered", correct, why, len(reply.cited),
                 reply.requests, reply.model_ms, reply.tokens_in, reply.tokens_out,
                 len(reply.lookups), reply.text)


def report(scores: list[Score]) -> dict[str, Any]:
    """The run as numbers: how many were shown, how many were right, and
    what it cost in requests, tokens and the model's time."""
    judged = [s for s in scores if s.correct is not None]
    by_q: dict[str, dict[str, int]] = {}
    for s in judged:
        q = by_q.setdefault(s.question, {"asked": 0, "correct": 0})
        q["asked"] += 1
        q["correct"] += int(bool(s.correct))
    times = sorted(s.model_ms for s in scores if s.requests)
    return {
        "asked": len(scores),
        "shown": sum(s.shown for s in scores),
        "judged": len(judged),
        "correct": sum(bool(s.correct) for s in judged),
        "by_question": by_q,
        "requests": sum(s.requests for s in scores),
        "tokens_in": sum(s.tokens_in for s in scores),
        "tokens_out": sum(s.tokens_out for s in scores),
        "model_ms_median": times[len(times) // 2] if times else None,
        "model_ms_slowest": times[-1] if times else None,
        "wrong": [{"incident": s.incident, "question": s.question, "why": s.why}
                  for s in judged if not s.correct],
    }


def plan(incidents: int, questions: list[str]) -> str:
    n = incidents * len(questions)
    return (f"{incidents} incidents x {len(questions)} questions = {n} questions, "
            f"at least {n} requests (more when the model looks things up), each "
            "carrying the whole incident summary - about 8,000 tokens.")


async def _main(args: argparse.Namespace) -> int:
    from redis.asyncio import Redis

    from app.core.config import get_settings
    from app.db.session import get_sessionmaker
    from app.llm import providers

    questions = [q.strip() for q in args.questions.split(",") if q.strip()]
    unknown = [q for q in questions if q not in QUESTIONS]
    if unknown:
        print(f"unknown question: {', '.join(unknown)}. Known: {', '.join(QUESTIONS)}")
        return 2
    async with get_sessionmaker()() as session:
        provider = await providers.active(session, with_key=True)
        if provider is None:
            print("The assistant is off: no provider is in use.")
            return 2
        if args.incident:
            ids = list(args.incident)
        else:
            # Device-rooted incidents that reached at least one other device:
            # the ones with a cause to name and rooms to list.
            ids = list((await session.execute(text("""
                SELECT id::text FROM anomaly_incident
                 WHERE state = 'resolved' AND root_device_id IS NOT NULL
                   AND cardinality(member_alarm_ids) > 1
                 ORDER BY opened_at DESC LIMIT :n
            """), {"n": args.limit})).scalars().all())
        print(f"Provider: {provider.name} ({provider.model})"
              f"{' - data leaves the site' if provider.leaves_site else ''}")
        print(plan(len(ids), questions))
        if not args.yes:
            print("Nothing was asked. Add --yes to run it.")
            return 0
        redis = Redis.from_url(get_settings().redis_url)
        scores: list[Score] = []
        try:
            for incident_id in ids:
                scope = tools.Scope(session=session, incident_id=incident_id,
                                    username="replay", role="operator", redis=redis)
                summary = await tools.call(scope, "get_incident_summary", {})
                if "error" in summary:
                    continue
                for q in questions:
                    s = await ask(scope, provider, q, summary)
                    scores.append(s)
                    mark = {True: "ok", False: "WRONG", None: "-"}[s.correct]
                    print(f"{s.incident} {q:9} {mark:5} {s.status:11} "
                          f"{s.model_ms / 1000:5.1f}s  {s.why}")
                    if s.status == "unavailable":
                        print("Stopping: the model could not be reached.")
                        break
                else:
                    continue
                break
        finally:
            await redis.aclose()
    out = report(scores)
    print(json.dumps({k: v for k, v in out.items() if k != "wrong"}, indent=2))
    for w in out["wrong"]:
        print(f"  wrong: {w['incident']} {w['question']}: {w['why']}")
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "provider": provider.name, "model": provider.model,
            "report": out, "answers": [asdict(s) for s in scores]}, indent=2, default=str),
            encoding="utf-8")
        print(f"written to {path}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--limit", type=int, default=5, help="how many recent incidents")
    parser.add_argument("--incident", action="append", help="an incident id (repeatable)")
    parser.add_argument("--questions", default="cause,affected,scope",
                        help=f"comma-separated: {', '.join(QUESTIONS)}")
    parser.add_argument("--out", help="write the full run to this JSON file")
    parser.add_argument("--yes", action="store_true",
                        help="actually ask the model; without it only the plan is printed")
    sys.exit(asyncio.run(_main(parser.parse_args())))


if __name__ == "__main__":
    main()
