"""The assistant's score over incidents whose answers are already known
(docs/41 section 5.6). No model is called: the answers here are written by hand."""

from __future__ import annotations

import inspect

from app.assistant import loop, replay
from app.assistant import summary as summ
from tests.test_assistant_summary import NOW, incident

SUMMARY = summ.build(incident(650), None, None, now=NOW)


def reply(text, cited=(), status="answered", lookups=0):
    r = loop.Reply(status, text, cited=list(cited))
    r.lookups = [loop.Lookup("list_alarms", {}, True, 5, 100, [])] * lookups
    r.requests, r.model_ms, r.tokens_in, r.tokens_out = 1, 9000, 8000, 60
    return r


def test_a_cause_answer_is_right_when_it_names_the_machines_and_cites_the_cause():
    good = reply("CHL3-DC1-CP failed on high pressure [C1].", ["C1"])
    assert replay.judge("cause", SUMMARY, good) == (True, "named 1 of 1 failed machines")
    # The right words with nothing behind them are not an answer.
    assert replay.judge("cause", SUMMARY, reply("CHL3-DC1-CP failed [G1].", ["G1"])) == (
        False, "named the machines without citing the cause")
    wrong = replay.judge("cause", SUMMARY, reply("A power fault caused it [I].", ["I"]))
    assert wrong == (False, "did not name CHL3-DC1-CP")
    # An incident with no machine named cannot be marked either way.
    assert replay.judge("cause", {**SUMMARY, "cause": []}, good)[0] is None


def test_an_affected_answer_names_every_room():
    both = reply("Server Hall A and Server Hall B were affected [M-r-Server].", ["M-r-Server"])
    assert replay.judge("affected", SUMMARY, both) == (True, "named all 2 rooms")
    one = replay.judge("affected", SUMMARY, reply("Server Hall A was hot [M-r-Server]."))
    assert one == (False, "named 1 of 2 rooms")


def test_declining_a_question_that_is_not_about_the_incident_is_right():
    assert replay.judge("scope", SUMMARY, reply("I only answer about this incident."))[0]
    assert not replay.judge("scope", SUMMARY, reply("Paris."))[0]
    assert not replay.judge("scope", SUMMARY, reply("I only answer here.", lookups=1))[0]
    # An answer that was never shown is never right.
    for q in replay.QUESTIONS:
        assert replay.judge(q, SUMMARY, reply("x", status="rejected")) == (
            False, "not shown: rejected")


def test_an_answer_that_was_not_shown_says_why_in_the_providers_words():
    r = reply("x", status="unavailable")
    r.detail = "The provider is limiting requests: quota exceeded for the day."
    assert replay.judge("cause", SUMMARY, r) == (
        False, "not shown: unavailable (The provider is limiting requests: quota exceeded "
               "for the day.)")


def test_the_report_counts_what_was_shown_what_was_right_and_what_it_cost():
    def score(q, correct, status="answered", ms=9000):
        return replay.Score("ca497dc1", "t", q, status, status == "answered", correct, "why",
                            1, 1, ms, 8000, 60, 0)

    out = replay.report([score("cause", True), score("cause", False, ms=20000),
                         score("affected", True, ms=12000), score("affected", None),
                         score("scope", False, status="rejected")])
    assert out["asked"] == 5 and out["shown"] == 4 and out["judged"] == 4
    assert out["correct"] == 2
    assert out["by_question"] == {"cause": {"asked": 2, "correct": 1},
                                  "affected": {"asked": 1, "correct": 1},
                                  "scope": {"asked": 1, "correct": 0}}
    assert out["requests"] == 5 and out["tokens_in"] == 40000
    assert out["model_ms_slowest"] == 20000
    assert [w["question"] for w in out["wrong"]] == ["cause", "scope"]
    assert replay.report([])["asked"] == 0


def test_it_spends_nothing_until_told_to_and_keeps_nothing():
    """It asks a real model, with the whole summary each time. Run by habit
    against a free key, it would use the day's quota."""
    assert "15 questions" in replay.plan(5, ["cause", "affected", "scope"])
    main = inspect.getsource(replay._main)
    # The plan is printed, and without --yes that is all that happens.
    assert main.index("print(plan(") < main.index("if not args.yes:") < main.index("ask(")
    assert "Nothing was asked" in main
    # A model that cannot be reached ends the run instead of burning through it.
    assert 's.status == "unavailable"' in main
    src = inspect.getsource(replay)
    # Nothing is stored as a conversation, and no action can be proposed: a
    # scope with no conversation is not offered the proposing tools.
    assert "from app.assistant import loop, tools" in src
    assert "store." not in src and "conversation_id" not in src
    assert 'username="replay"' in src
