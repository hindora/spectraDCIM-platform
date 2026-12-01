"""Settings > AI providers (docs/41 phase 1): what may be saved, what a test
reports, and what must never import the model."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
from pathlib import Path

import httpx
import pytest

from app.api.v1 import llm as api
from app.llm import client
from app.llm import providers as store

APP = Path(__file__).resolve().parents[1] / "app"

CLAUDE = {"kind": "anthropic", "name": "Claude production",
          "model": "claude-opus-5-5", "api_key": "sk-ant-test-0123456789abcd"}
LOCAL = {"kind": "openai_compatible", "name": "Hall GPU server",
         "model": "llama3.1:70b", "base_url": "http://10.0.0.5:11434/v1/"}


def saved(raw: dict, pid: str = "p1") -> store.Provider:
    p = store.clean(raw, store.Provider())
    p.id = pid
    return p


# ------------------------------------------------------------ what is saved

def test_a_claude_provider_and_a_self_hosted_one_can_be_saved():
    c = store.clean(CLAUDE, store.Provider())
    assert c.base_url == "" and c.leaves_site and not c.on_site
    assert c.api_key_hint == "…abcd"

    s = store.clean({**LOCAL, "on_site": True}, store.Provider())
    # The trailing slash goes; no key is needed; nothing leaves the site.
    assert s.base_url == "http://10.0.0.5:11434/v1" and s.api_key_hint is None
    assert s.on_site and not s.leaves_site
    # Not ticked: it is somebody else's server until an admin says otherwise.
    assert store.clean(LOCAL, store.Provider()).leaves_site


def test_a_vendors_api_is_never_on_site_whatever_is_ticked():
    p = store.clean({**CLAUDE, "on_site": True}, store.Provider())
    assert p.leaves_site and p.public()["on_site"] is False


@pytest.mark.parametrize("change, said", [
    ({"kind": "mystery"}, "provider types"),
    ({"name": ""}, "name"),
    ({"name": "x" * 61}, "longer than 60"),
    ({"model": ""}, "model name is needed"),
    ({"model": "has space"}, "not a model name"),
    ({"api_key": ""}, "needs an API key"),
    ({"api_key": "two words"}, "not an API key"),
    ({"timeout_s": 2}, "between 5 and 600"),
    ({"timeout_s": "soon"}, "number of seconds"),
])
def test_what_cannot_be_saved_says_why(change, said):
    with pytest.raises(store.ProviderError, match=said):
        store.clean({**CLAUDE, **change}, store.Provider())


@pytest.mark.parametrize("url, said", [
    ("ftp://10.0.0.5/v1", "http:// or https://"),
    ("http://", "no host"),
    ("http://user:pw@10.0.0.5/v1", "user name or password"),
    ("http://10.0.0.5/v1?x=1", r"\? or #"),
    ("http://10.0.0.5:port/v1", "port"),
    # Where cloud metadata services live. Nothing a model runs on is there.
    ("http://169.254.169.254/latest", "model server"),
    ("http://0.0.0.0:8000/v1", "model server"),
    ("http://10.0.0.5 /v1", "space"),
])
def test_an_address_the_server_must_not_call_is_refused(url, said):
    with pytest.raises(store.ProviderError, match=said):
        store.clean({**LOCAL, "base_url": url}, store.Provider())


def test_a_self_hosted_provider_needs_an_address_and_a_vendor_needs_https():
    with pytest.raises(store.ProviderError, match="address is needed"):
        store.clean({**LOCAL, "base_url": ""}, store.Provider())
    with pytest.raises(store.ProviderError, match="over https"):
        store.clean({**CLAUDE, "base_url": "http://gateway.example/v1"}, store.Provider())
    # A gateway in front of a vendor is fine, over https.
    assert store.clean({**CLAUDE, "base_url": "https://gateway.example"},
                       store.Provider()).base_url == "https://gateway.example"


def test_a_key_goes_over_plain_http_only_to_a_private_address():
    key = {"api_key": "local-key-0123456789"}
    for private in ("http://10.0.0.5:8000/v1", "http://127.0.0.1:11434/v1",
                    "http://localhost:1234/v1", "http://192.168.1.50/v1"):
        assert store.clean({**LOCAL, **key, "base_url": private}, store.Provider())
    # A public address, and a host NAME (which cannot be shown to be private).
    for exposed in ("http://8.8.8.8/v1", "http://models.example.com/v1"):
        with pytest.raises(store.ProviderError, match="plain http"):
            store.clean({**LOCAL, **key, "base_url": exposed}, store.Provider())
        # Without a key there is nothing to expose; over https it is sealed.
        assert store.clean({**LOCAL, "base_url": exposed}, store.Provider())
    assert store.clean({**LOCAL, **key, "base_url": "https://models.example.com/v1"},
                       store.Provider())


def test_the_key_never_leaves_and_is_kept_unless_replaced():
    p = saved(CLAUDE)
    view = json.dumps(p.public(), default=str)
    assert CLAUDE["api_key"] not in view and "api_key_secret" not in view
    assert p.public()["api_key_set"] and CLAUDE["api_key"] not in repr(p)

    # Absent keeps it; a new one replaces it; empty removes it - and a vendor
    # cannot be left without one.
    kept = store.clean({"name": "Renamed"}, p)
    assert kept.api_key == CLAUDE["api_key"] and kept.name == "Renamed"
    assert store.clean({"api_key": "sk-ant-other-9876543210wxyz"}, p).api_key_hint == "…wxyz"
    with pytest.raises(store.ProviderError, match="needs an API key"):
        store.clean({"api_key": ""}, p)
    # A short key shows nothing of itself.
    assert store.clean({**LOCAL, "api_key": "abc123"}, store.Provider()).api_key_hint == "saved"


def test_a_providers_type_cannot_be_changed_once_saved():
    with pytest.raises(store.ProviderError, match="type cannot be changed"):
        store.clean({"kind": "openai"}, saved(CLAUDE))


def test_changing_what_was_tested_means_testing_again():
    p = saved(CLAUDE)
    same = store.clean({"name": "Renamed", "timeout_s": 90}, p)
    assert not store.retest_needed(p, same, {"name": "Renamed", "timeout_s": 90})
    for raw in ({"model": "claude-sonnet-5-5"}, {"base_url": "https://gateway.example"},
                {"api_key": "sk-ant-other-9876543210wxyz"}):
        assert store.retest_needed(p, store.clean(raw, p), raw), raw

    # And the store takes a retested provider out of use in the same write.
    src = inspect.getsource(store.update)
    assert "tested_ok = NULL" in src and "is_active = false" in src


def test_only_a_provider_that_passed_its_test_can_be_put_in_use():
    src = inspect.getsource(api.activate_provider)
    assert "if not p.tested_ok" in src
    assert src.index("if not p.tested_ok") < src.index("set_active")
    # One in use at a time: off first, then the one, and the database agrees.
    assert inspect.getsource(store.set_active).index("is_active = false") \
        < inspect.getsource(store.set_active).index("is_active = true")
    migration = next((APP.parent / "alembic" / "versions").glob("0140_*.py")).read_text("utf-8")
    assert "ON llm_provider (is_active) WHERE is_active" in migration
    # A provider in use is not deleted by tidying the list.
    assert "is_active" in inspect.getsource(api.delete_provider)


def test_every_route_is_admin_except_the_status_any_user_reads():
    for route in api.router.routes:
        src = inspect.getsource(route.endpoint)
        if route.endpoint is api.get_status:
            assert "current_principal" in src and "require_role" not in src
            # No address and nothing about the key.
            assert "base_url" not in src and "api_key" not in src
        else:
            assert 'require_role("admin")' in src, route.path
    # Every change leaves an audit row, written from the public view.
    for fn in (api.create_provider, api.update_provider, api.delete_provider,
               api.test_provider, api.activate_provider, api.deactivate):
        assert "await _audit(" in inspect.getsource(fn), fn.__name__


# --------------------------------------------------------------- the test

def fake_server(monkeypatch, handler):
    """Stand a fake model server in for the network."""
    def _http(p):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                 timeout=float(p.timeout_s), follow_redirects=False)
    monkeypatch.setattr(client, "_http", _http)


def test_a_self_hosted_server_that_answers_passes(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": " OK\n"}}]})

    fake_server(monkeypatch, handler)
    result = asyncio.run(client.probe(saved({**LOCAL, "api_key": "local-key-0123456789"})))
    assert result.ok and result.reply == "OK" and result.detail == "It replied: OK"
    assert seen["url"] == "http://10.0.0.5:11434/v1/chat/completions"
    assert seen["auth"] == "Bearer local-key-0123456789"
    assert seen["body"]["model"] == "llama3.1:70b"
    # No key, no header: an empty Bearer is refused by some servers.
    asyncio.run(client.probe(saved(LOCAL)))
    assert seen["auth"] is None


@pytest.mark.parametrize("response, said", [
    (httpx.Response(401, json={"error": {"message": "bad key"}}), "key was not accepted"),
    (httpx.Response(403), "key was not accepted"),
    (httpx.Response(404, json={"error": "model not found"}), "Nothing answered there"),
    (httpx.Response(429), "limiting requests. Try again shortly."),
    # A quota is not a rate: the provider's words are what tell them apart.
    (httpx.Response(429, json=[{"error": {"message": "Quota exceeded for metric x, limit: 0"}}]),
     "limiting requests: Quota exceeded for metric x, limit: 0. If this is a quota"),
    (httpx.Response(500, json={"error": {"message": "boom\x00\nbang"}}), "500 boom bang"),
    # Gemini wraps its error in a list. Its reason must not be thrown away:
    # the first live test here said only "400".
    (httpx.Response(400, json=[{"error": {"code": 400, "message": "models/Argon is not found"}}]),
     "refused the request: models/Argon is not found. Check the model name"),
    (httpx.Response(400, json={"message": "bad request body"}), "bad request body"),
    (httpx.Response(400), "refused the request. Check the model name"),
    # The address that was checked is the address called.
    (httpx.Response(302, headers={"location": "http://169.254.169.254/"}), "redirects"),
    (httpx.Response(200, text="<html>router login</html>"), "not as a model server"),
    (httpx.Response(200, json={"hello": "world"}), "not with a chat reply"),
    (httpx.Response(200, content=b"x" * (client.MAX_BODY_BYTES + 10)), "too large"),
])
def test_a_failed_test_says_what_went_wrong(monkeypatch, response, said):
    fake_server(monkeypatch, lambda request: response)
    result = asyncio.run(client.probe(saved(LOCAL)))
    assert not result.ok and said in result.detail, result.detail
    # One line a person can read: nothing a server sent can break the page.
    assert "\n" not in result.detail and "\x00" not in result.detail


def test_a_server_that_does_not_answer_is_a_result_not_an_exception(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("refused")

    def stall(request):
        raise httpx.ReadTimeout("slow")

    fake_server(monkeypatch, refuse)
    assert asyncio.run(client.probe(saved(LOCAL))).detail == "Could not reach that address."
    fake_server(monkeypatch, stall)
    assert asyncio.run(client.probe(saved(LOCAL))).detail == "No answer within 60 seconds."


def test_models_are_listed_sorted_and_a_silent_provider_says_so(monkeypatch):
    fake_server(monkeypatch, lambda r: httpx.Response(
        200, json={"data": [{"id": "qwen2.5"}, {"id": "llama3.1:70b"}, {"id": "qwen2.5"}]}))
    assert asyncio.run(client.list_models(saved(LOCAL))) == ["llama3.1:70b", "qwen2.5"]
    # Gemini lists "models/x" and documents "x": the documented name is offered.
    gemini = saved({"kind": "gemini", "name": "Gemini", "model": "gemini-4-argon",
                    "api_key": "AIza-test-0123456789abcd"})
    listed = [{"id": f"models/{m}"} for m in (
        "gemini-4-argon", "gemini-3.8-flash", "gemini-3.8-flash-tts", "gemini-3-pro-image",
        "gemini-3.8-live", "gemini-embedding-001", "gemini-3.5-transcribe", "veo-4", "imagen-5")]
    fake_server(monkeypatch, lambda r: httpx.Response(200, json={"data": listed}))
    # Only what can hold a conversation: not speech, image, video or embedding.
    assert asyncio.run(client.list_models(gemini)) == ["gemini-3.8-flash", "gemini-4-argon"]
    # Another server's list is left exactly as it gave it.
    assert len(asyncio.run(client.list_models(saved(LOCAL)))) == 9
    assert "gemini-4-argon" in store.KINDS["gemini"].models
    fake_server(monkeypatch, lambda r: httpx.Response(200, json={"object": "list"}))
    with pytest.raises(client.ProviderUnavailableError, match="does not list its models"):
        asyncio.run(client.list_models(saved(LOCAL)))


def test_claude_goes_through_its_own_sdk_and_its_errors_are_sentences():
    anthropic = pytest.importorskip("anthropic")
    import httpx2

    p = saved(CLAUDE)
    sdk = client._anthropic_client(p)
    # One attempt, and the validated address is the one called.
    assert sdk.max_retries == 0 and sdk._client.follow_redirects is False

    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")

    def status(code: int, cls):
        return cls("nope", response=httpx2.Response(code, request=request), body=None)

    cases = [
        (anthropic.APITimeoutError(request=request), "No answer within 60 seconds."),
        (anthropic.APIConnectionError(request=request), "Could not reach that address."),
        (status(401, anthropic.AuthenticationError), "The key was not accepted."),
        (status(403, anthropic.PermissionDeniedError), "not allowed to use this model"),
        (status(404, anthropic.NotFoundError), "does not have a model called claude-opus-5-5"),
        (status(429, anthropic.RateLimitError), "limiting requests"),
        (status(500, anthropic.InternalServerError), "answered with an error: 500"),
    ]
    for exc, said in cases:
        assert said in str(client._anthropic_failure(exc, p)), type(exc).__name__


def test_without_the_sdk_a_claude_test_says_so(monkeypatch):
    import builtins

    real = builtins.__import__

    def no_sdk(name, *args, **kwargs):
        if name == "anthropic":
            raise ImportError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_sdk)
    result = asyncio.run(client.probe(saved(CLAUDE)))
    assert not result.ok and "not installed" in result.detail


# ---------------------------------------- what must never import the model

def test_nothing_that_decides_an_alarm_imports_the_model():
    """A model explains and drafts. It is not in detection, severity,
    correlation, acknowledgement or clearing - and an earlier plan said a
    test enforced that when none did (docs/41 section 2)."""
    forbidden = re.compile(
        r"^\s*(from\s+app\.(llm|assistant)\b|import\s+app\.(llm|assistant)\b|"
        r"from\s+app\s+import\s+.*\b(llm|assistant)\b|import\s+anthropic\b|"
        r"from\s+anthropic\b)", re.MULTILINE)
    deciding = [*(APP / "alarms").rglob("*.py"), *(APP / "ingest").rglob("*.py"),
                *(APP / "analytics").rglob("*.py"),
                APP / "repositories" / "alarms.py", APP / "api" / "v1" / "alarms.py"]
    assert len(deciding) > 20
    guilty = [str(f.relative_to(APP)) for f in deciding
              if forbidden.search(f.read_text(encoding="utf-8"))]
    assert not guilty, guilty
    # And the SDK is loaded only inside the functions that use it.
    top = client.__dict__
    assert "anthropic" not in top


def test_the_model_list_is_asked_for_a_form_that_is_not_saved_yet():
    """The model field lists the provider's models as the form is filled in.
    That is the same outbound call with the same secret as a save, so the
    address and key are checked the same way."""
    d = store.clean_connection({"kind": "gemini", "api_key": "AIza-test-0123456789abcd"},
                               store.Provider())
    assert d.api_key and d.effective_base_url.endswith("/v1beta/openai") and d.timeout_s <= 30
    with pytest.raises(store.ProviderError, match="API key to see its models"):
        store.clean_connection({"kind": "openai"}, store.Provider())
    with pytest.raises(store.ProviderError, match="model server"):
        store.clean_connection({"kind": "openai_compatible",
                                "base_url": "http://169.254.169.254/v1"}, store.Provider())
    with pytest.raises(store.ProviderError, match="plain http"):
        store.clean_connection({"kind": "openai_compatible", "api_key": "abcdefghijklmnop",
                                "base_url": "http://models.example.com/v1"}, store.Provider())
    # An edit's key field is empty unless the key is being replaced: the
    # saved one is used, and it is never sent back to the browser.
    kept = store.clean_connection({"api_key": ""}, saved(CLAUDE))
    assert kept.api_key == CLAUDE["api_key"]
    src = inspect.getsource(api.provider_models)
    assert "with_key=True" in src and "clean_connection" in src
    # The key travels in a body, never in a URL.
    assert any(r.path.endswith("/models") and "POST" in r.methods for r in api.router.routes)
    assert not any("GET" in r.methods and r.path.endswith("/models") for r in api.router.routes)
