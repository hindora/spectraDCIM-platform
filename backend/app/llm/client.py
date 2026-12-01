"""Talking to a configured provider: does it answer, and which models has it.

Phase 1 of docs/41 needs two questions answered per provider kind - a
connection test and a model list - and nothing more. The conversation itself
(tools, streaming) arrives with the chat and is added here, kind by kind.

Two transports:

- **Claude** goes through Anthropic's own SDK, which knows its API's errors
  by type and keeps up with it.
- **Everything else** speaks the OpenAI chat API, and is called with the
  HTTP client the backend already has. Three kinds share one implementation
  because, on the wire, they are one.

A test never raises. It returns what happened as a sentence an administrator
can act on, because that sentence is the feature.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.llm.providers import Provider

#: Small, unambiguous, and cheap: a model that can return this can be reached,
#: accepts the key, and has the model named.
PROBE_PROMPT = "Reply with the single word OK."

#: Room for a model that thinks before it answers. A smaller ceiling can be
#: spent entirely on reasoning and come back with no text at all.
PROBE_MAX_TOKENS = 512

#: The most a provider's answer may be before it is cut off. An address an
#: administrator typed is not a promise about what is behind it.
MAX_BODY_BYTES = 1_000_000

#: How many models a list shows. A gateway can front hundreds.
MAX_MODELS = 300

#: Parts of a Gemini model code that mean it is not a text chat model.
_NOT_CHAT = re.compile(r"(tts|image|audio|live|embedding|transcribe|translate|"
                       r"computer-use|video|robotics)")

_SDK_MISSING = ("The Claude SDK is not installed on this server "
                "(the Python package 'anthropic').")


@dataclass
class ProbeResult:
    ok: bool
    detail: str
    ms: int = 0
    reply: str | None = None


class ProviderUnavailableError(Exception):
    """A request that could not be answered, already in words for a person."""


def _short(text: Any, limit: int = 160) -> str:
    """A provider's own words, made safe to show: one line, no control
    characters, not long. It is text from outside, shown as text."""
    s = " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


async def probe(p: Provider) -> ProbeResult:
    """One small request, timed. Never raises."""
    started = time.monotonic()
    try:
        reply = await (_anthropic_reply(p) if p.kind == "anthropic" else _openai_reply(p))
    except ProviderUnavailableError as exc:
        return ProbeResult(False, str(exc), int((time.monotonic() - started) * 1000))
    ms = int((time.monotonic() - started) * 1000)
    shown = _short(reply, 80)
    return ProbeResult(True, f"It replied: {shown}" if shown else "It answered.", ms, shown)


async def list_models(p: Provider) -> list[str]:
    """The model names the provider offers this key, sorted. Raises
    ProviderUnavailableError with the reason when it will not say."""
    models = await (_anthropic_models(p) if p.kind == "anthropic" else _openai_models(p))
    return sorted(set(models))[:MAX_MODELS]


# ------------------------------------------------------------------ Claude

def _anthropic_client(p: Provider) -> Any:
    try:
        import anthropic
    except ImportError as exc:
        raise ProviderUnavailableError(_SDK_MISSING) from exc
    kwargs: dict[str, Any] = {
        "api_key": p.api_key or "",
        "timeout": float(p.timeout_s),
        # One attempt: a test that quietly retried three times would report a
        # flaky provider as a slow, healthy one.
        "max_retries": 0,
        # The address that was validated is the address called.
        "http_client": anthropic.DefaultAsyncHttpxClient(follow_redirects=False),
    }
    if p.base_url:
        kwargs["base_url"] = p.base_url
    return anthropic.AsyncAnthropic(**kwargs)


def _anthropic_failure(exc: Exception, p: Provider) -> ProviderUnavailableError:
    import anthropic

    # Most specific first: a timeout is a kind of connection error, and the
    # status errors share one base.
    if isinstance(exc, anthropic.APITimeoutError):
        return ProviderUnavailableError(f"No answer within {p.timeout_s} seconds.")
    if isinstance(exc, anthropic.APIConnectionError):
        return ProviderUnavailableError("Could not reach that address.")
    if isinstance(exc, anthropic.AuthenticationError):
        return ProviderUnavailableError("The key was not accepted.")
    if isinstance(exc, anthropic.PermissionDeniedError):
        return ProviderUnavailableError("The key is not allowed to use this model.")
    if isinstance(exc, anthropic.NotFoundError):
        return ProviderUnavailableError(
            f"The provider does not have a model called {p.model}.")
    if isinstance(exc, anthropic.RateLimitError):
        return ProviderUnavailableError("The provider is limiting requests. Try again shortly.")
    if isinstance(exc, anthropic.APIStatusError):
        if 300 <= exc.status_code < 400:
            return ProviderUnavailableError(
                "That address redirects somewhere else. Use the final address.")
        return ProviderUnavailableError(
            f"The provider answered with an error: {exc.status_code} {_short(exc.message)}")
    return ProviderUnavailableError(f"The request failed: {_short(exc)}")


async def _anthropic_reply(p: Provider) -> str:
    import_guard = _anthropic_client(p)   # raises ProviderUnavailableError without the SDK
    import anthropic

    try:
        async with import_guard as client:
            message = await client.messages.create(
                model=p.model, max_tokens=PROBE_MAX_TOKENS,
                messages=[{"role": "user", "content": PROBE_PROMPT}])
    except anthropic.APIError as exc:
        raise _anthropic_failure(exc, p) from exc
    if message.stop_reason == "refusal":
        raise ProviderUnavailableError("The model declined the test question.")
    # Text blocks only: a reply can also carry thinking blocks.
    return "".join(b.text for b in message.content if b.type == "text").strip()


async def _anthropic_models(p: Provider) -> list[str]:
    client_obj = _anthropic_client(p)
    import anthropic

    found: list[str] = []
    try:
        async with client_obj as client:
            async for model in client.models.list(limit=100):
                found.append(model.id)
                if len(found) >= MAX_MODELS:
                    break
    except anthropic.APIError as exc:
        raise _anthropic_failure(exc, p) from exc
    return found


# ------------------------------------------------- OpenAI-compatible kinds

def _http(p: Provider) -> httpx.AsyncClient:
    """The HTTP client for one request. A function so a test can stand a fake
    server in its place."""
    return httpx.AsyncClient(timeout=float(p.timeout_s), follow_redirects=False)


async def _call(p: Provider, method: str, path: str,
                body: dict[str, Any] | None = None) -> dict[str, Any]:
    """One JSON request to an OpenAI-compatible endpoint, with every way it
    can fail turned into a sentence."""
    url = f"{p.effective_base_url}{path}"
    headers = {"Accept": "application/json"}
    if p.api_key:
        headers["Authorization"] = f"Bearer {p.api_key}"
    try:
        async with _http(p) as http, http.stream(
                method, url, headers=headers, json=body) as response:
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                raw += chunk
                if len(raw) > MAX_BODY_BYTES:
                    raise ProviderUnavailableError(
                        "The answer was too large to be a model's reply. "
                        "Check the address.")
            status = response.status_code
    except httpx.TimeoutException as exc:
        raise ProviderUnavailableError(f"No answer within {p.timeout_s} seconds.") from exc
    except httpx.HTTPError as exc:
        raise ProviderUnavailableError("Could not reach that address.") from exc

    try:
        parsed: Any = json.loads(raw) if raw else {}
    except ValueError:
        parsed = None
    if 200 <= status < 300:
        if not isinstance(parsed, dict):
            raise ProviderUnavailableError(
                "The address answered, but not as a model server does. "
                "Check that it ends in /v1.")
        return parsed
    said = _said(parsed, 240)
    if 300 <= status < 400:
        raise ProviderUnavailableError(
            "That address redirects somewhere else. Use the final address.")
    if status in (401, 403):
        raise ProviderUnavailableError("The key was not accepted.")
    if status == 404:
        raise ProviderUnavailableError(
            f"Nothing answered there for the model {p.model}. Check the model "
            "name and that the address ends in /v1.")
    if status == 400:
        # Almost always the model name: the key was accepted, the request was
        # not. The provider's own words say which, so they go first.
        raise ProviderUnavailableError(
            f"The provider refused the request{': ' + said if said else ''}. "
            f"Check the model name ({p.model}); List models shows the ones "
            "this key can use.")
    if status == 429:
        # Two different things arrive as 429: "slow down", which passes, and
        # "this key has no quota for this model", which never will. Only the
        # provider's own words tell them apart, so they are shown: a free
        # Gemini key was told to "try again shortly" about a model its plan
        # does not include (2026-12-01).
        if not said:
            raise ProviderUnavailableError(
                "The provider is limiting requests. Try again shortly.")
        stop = "" if said.endswith((".", "!", "?", "…")) else "."
        raise ProviderUnavailableError(
            f"The provider is limiting requests: {said}{stop} If this is a "
            "quota and not a rate, the key's plan may not include this model. "
            "Try another model, or check the plan.")
    raise ProviderUnavailableError(
        f"The provider answered with an error: {status}{' ' + said if said else ''}")


def _said(parsed: Any, limit: int = 160) -> str:
    """The reason a provider gave, whatever shape it came in.

    OpenAI's shape is `{"error": {"message": ...}}`. Gemini's compatible API
    wraps the same thing in a list, and its first live test here reported a
    bare "400" with the reason thrown away (2026-12-01). Some servers send
    `{"error": "text"}` or `{"message": ...}`.
    """
    if isinstance(parsed, list):
        parsed = next((x for x in parsed if isinstance(x, dict)), None)
    if not isinstance(parsed, dict):
        return ""
    err = parsed.get("error", parsed.get("message"))
    if isinstance(err, dict):
        err = err.get("message") or err.get("status") or ""
    return _short(err or "", limit)


async def _openai_reply(p: Provider) -> str:
    # No token ceiling on purpose: the parameter's name differs between
    # servers and model generations, and a one-word answer needs none.
    data = await _call(p, "POST", "/chat/completions", {
        "model": p.model,
        "messages": [{"role": "user", "content": PROBE_PROMPT}],
    })
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ProviderUnavailableError(
            "The address answered, but not with a chat reply. "
            "Check that it ends in /v1.") from exc
    return str(content or "").strip()


async def _openai_models(p: Provider) -> list[str]:
    data = await _call(p, "GET", "/models")
    rows = data.get("data")
    if not isinstance(rows, list):
        raise ProviderUnavailableError("This provider does not list its models. Type the name.")
    ids = [str(r["id"]) for r in rows if isinstance(r, dict) and r.get("id")]
    if p.kind == "gemini":
        # Gemini lists "models/gemini-4-argon" and its documentation calls the
        # same model "gemini-4-argon" in every request. The name offered is
        # the one the documentation uses.
        ids = [i.removeprefix("models/") for i in ids]
        # And it lists everything the key can reach: speech, image, video,
        # embedding and live-audio models beside the ones that can hold a
        # conversation. A list to choose a chat model from has only those.
        ids = [i for i in ids if i.startswith("gemini-") and not _NOT_CHAT.search(i)]
    return ids


# =============================================================== conversation
#
# One turn of a conversation with tools, for either transport (docs/41 §5).
#
# A provider's own message format is kept, not translated: what a model
# returned is stored and sent back exactly as it came. That matters twice.
# Claude's reply can carry thinking blocks that are only valid replayed
# unchanged, and Gemini's tool calls carry a signature it wants back. So the
# loop never builds an assistant message; it appends `Turn.assistant`.

#: Room for an answer and the reasoning before it.
ANSWER_MAX_TOKENS = 8_000


@dataclass
class ToolCall:
    id: str
    name: str
    #: The arguments as the model gave them; `None` when they were not JSON.
    args: Any


@dataclass
class Turn:
    text: str
    tool_calls: list[ToolCall]
    #: end | tools | length | refused
    stop: str
    #: The provider's own assistant message, JSON-serialisable, to be
    #: appended to the conversation and replayed unchanged.
    assistant: dict[str, Any]
    tokens_in: int | None = None
    tokens_out: int | None = None


def user_message(p: Provider, text: str) -> dict[str, Any]:
    return {"role": "user", "content": text}


def tool_results(p: Provider, results: list[tuple[ToolCall, str, bool]]) -> list[dict[str, Any]]:
    """The messages that carry tool results back, in the provider's form.
    Claude takes every result of a turn in ONE user message; the OpenAI form
    takes one `tool` message per call."""
    if p.kind == "anthropic":
        return [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call.id, "content": body,
             **({"is_error": True} if failed else {})}
            for call, body, failed in results]}]
    return [{"role": "tool", "tool_call_id": call.id, "content": body}
            for call, body, _ in results]


async def chat(p: Provider, system: str, messages: list[dict[str, Any]],
               tools: list[dict[str, Any]]) -> Turn:
    """One request: the conversation so far in, one assistant turn out.
    Raises ProviderUnavailableError, in words for a person, when it cannot."""
    if p.kind == "anthropic":
        return await _anthropic_chat(p, system, messages, tools)
    return await _openai_chat(p, system, messages, tools)


async def _anthropic_chat(p: Provider, system: str, messages: list[dict[str, Any]],
                          tools: list[dict[str, Any]]) -> Turn:
    client_obj = _anthropic_client(p)
    import anthropic

    try:
        async with client_obj as client:
            message = await client.messages.create(
                model=p.model, max_tokens=ANSWER_MAX_TOKENS,
                # The rules and the incident are the same for every question
                # about a closed incident: cached, they are read at a tenth
                # of the price from the second question on.
                system=[{"type": "text", "text": system,
                         "cache_control": {"type": "ephemeral"}}],
                tools=[{"name": t["name"], "description": t["description"],
                        "input_schema": t["input_schema"]} for t in tools],
                messages=messages)
    except anthropic.APIError as exc:
        raise _anthropic_failure(exc, p) from exc
    # Every block, as it came: text, tool calls, and thinking blocks, which
    # are only valid sent back unchanged.
    blocks = [b.model_dump(mode="json", exclude_none=True) for b in message.content]
    calls = [ToolCall(b["id"], b["name"], b.get("input"))
             for b in blocks if b.get("type") == "tool_use"]
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
    stop = {"end_turn": "end", "tool_use": "tools", "max_tokens": "length",
            "refusal": "refused", "stop_sequence": "end",
            "pause_turn": "end"}.get(message.stop_reason or "", "end")
    if calls and stop == "end":
        stop = "tools"
    usage = message.usage
    return Turn(text, calls, stop, {"role": "assistant", "content": blocks},
                getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None))


def _openai_tool(p: Provider, t: dict[str, Any]) -> dict[str, Any]:
    schema = dict(t["input_schema"])
    if p.kind == "gemini":
        # Gemini reads a subset of JSON Schema. Arguments are checked here
        # before a tool runs, so nothing is lost by not asking it to.
        schema.pop("additionalProperties", None)
        if not schema.get("required"):
            schema.pop("required", None)
    return {"type": "function", "function": {
        "name": t["name"], "description": t["description"], "parameters": schema}}


async def _openai_chat(p: Provider, system: str, messages: list[dict[str, Any]],
                       tools: list[dict[str, Any]]) -> Turn:
    request: dict[str, Any] = {
        "model": p.model,
        "messages": [{"role": "system", "content": system}, *messages],
        "tools": [_openai_tool(p, t) for t in tools],
    }
    if p.kind == "gemini":
        # Gemini thinks before every reply and it cannot be turned off; left
        # at its default it took ten seconds to say it only answers about
        # this incident (2026-12-01). The answers here are read off data in
        # front of it, not reasoned out.
        request["reasoning_effort"] = "low"
    data = await _call(p, "POST", "/chat/completions", request)
    try:
        choice = data["choices"][0]
        message = choice["message"]
        if not isinstance(message, dict):
            raise TypeError
    except (KeyError, IndexError, TypeError) as exc:
        raise ProviderUnavailableError(
            "The model answered in a form that is not a chat reply.") from exc
    calls = []
    for c in message.get("tool_calls") or []:
        fn = c.get("function") or {}
        raw = fn.get("arguments")
        if isinstance(raw, str):
            try:
                args: Any = json.loads(raw) if raw.strip() else {}
            except ValueError:
                args = None
        else:
            args = raw if raw is not None else {}
        calls.append(ToolCall(str(c.get("id") or f"call_{len(calls)}"),
                              str(fn.get("name") or ""), args))
    finish = choice.get("finish_reason")
    stop = ("tools" if calls else "length" if finish == "length"
            else "refused" if finish == "content_filter" else "end")
    usage = data.get("usage") or {}
    # The message exactly as it came, whatever else the provider put in it.
    assistant = {**message, "role": "assistant"}
    return Turn(str(message.get("content") or "").strip(), calls, stop, assistant,
                usage.get("prompt_tokens"), usage.get("completion_tokens"))
