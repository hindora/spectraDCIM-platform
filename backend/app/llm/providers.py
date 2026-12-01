"""Configured model providers: what one is, what may be saved, and the store.

A provider is a kind (whose API it speaks), an address, a model name and
usually a key. Four kinds cover what an operator can buy or host today:

  anthropic          Claude, through Anthropic's own API.
  openai             OpenAI's API.
  gemini             Google's Gemini API, through its OpenAI-compatible surface.
  openai_compatible  Anything else that speaks the OpenAI chat API - which is
                     what every common self-hosted server does (Ollama, vLLM,
                     llama.cpp, LM Studio), and most gateways and proxies too.

The catalogue below is the only place a kind's defaults live; the settings
page is drawn from it, so adding a kind is one entry here and one pair of
functions in `client.py`.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decrypt_secret, encrypt_secret


@dataclass(frozen=True)
class Kind:
    id: str
    label: str
    #: Who receives what is sent, in the sentence the form shows.
    recipient: str
    #: Used when the administrator leaves the address empty. Empty here means
    #: there is no default and one must be given (a self-hosted endpoint).
    default_base_url: str
    needs_key: bool
    #: A vendor's API: what is sent leaves the site, whatever anybody ticks.
    vendor: bool
    #: Offered in the model field. Suggestions only - any model name the
    #: provider accepts can be typed, and "List models" asks the provider.
    models: tuple[str, ...] = ()
    #: One sentence for the form, on what choosing this kind means.
    note: str = ""


KINDS: dict[str, Kind] = {k.id: k for k in (
    Kind("anthropic", "Anthropic Claude", "Anthropic", "", True, True,
         ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"),
         "Claude through Anthropic's API. Leave the address empty unless "
         "requests go through a gateway."),
    Kind("openai", "OpenAI", "OpenAI", "https://api.openai.com/v1", True, True, (),
         "OpenAI's API. Use List models to see what the key can use."),
    Kind("gemini", "Google Gemini", "Google",
         "https://generativelanguage.googleapis.com/v1beta/openai", True, True,
         # Model codes as Google's models page writes them (2026-12-01).
         ("gemini-4-hydrogen", "gemini-4-argon", "gemini-4-neon", "gemini-4-carbon",
          "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite",
          "gemini-3.1-flash-lite"),
         "Gemini through its OpenAI-compatible API. Use a paid key: Google "
         "uses free-tier requests to improve its products."),
    Kind("openai_compatible", "Self-hosted or other", "that server", "", False, False, (),
         "A model server you run - Ollama, vLLM, llama.cpp, LM Studio - or any "
         "gateway that speaks the OpenAI chat API. The address usually ends "
         "in /v1."),
)}

MAX_NAME = 60
MAX_MODEL = 120
MAX_URL = 300
MAX_KEY = 500
TIMEOUT_RANGE = (5, 600)
DEFAULT_TIMEOUT_S = 60

_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$")


class ProviderError(ValueError):
    """A provider that cannot be saved, with a sentence a form can show."""


@dataclass
class Provider:
    id: str | None = None
    name: str = ""
    kind: str = "anthropic"
    base_url: str = ""
    model: str = ""
    api_key: str | None = field(default=None, repr=False)
    api_key_hint: str | None = None
    on_site: bool = False
    timeout_s: int = DEFAULT_TIMEOUT_S
    is_active: bool = False
    tested_at: datetime | None = None
    tested_ok: bool | None = None
    tested_detail: str | None = None
    tested_ms: int | None = None
    tested_by: str | None = None
    updated_at: datetime | None = None
    updated_by: str | None = None

    @property
    def effective_base_url(self) -> str:
        return self.base_url or KINDS[self.kind].default_base_url

    @property
    def leaves_site(self) -> bool:
        """Whether a question, and the data used to answer it, leaves the
        operator's network. True for every vendor API; for a self-hosted
        endpoint it is what the administrator declared."""
        return KINDS[self.kind].vendor or not self.on_site

    def public(self) -> dict[str, Any]:
        """What the API may return. Never the key - only that one is saved,
        and its last four characters so two keys can be told apart."""
        kind = KINDS[self.kind]
        return {
            "id": self.id, "name": self.name,
            "kind": self.kind, "kind_label": kind.label,
            "recipient": kind.recipient,
            "base_url": self.base_url,
            "effective_base_url": self.effective_base_url,
            "model": self.model,
            "api_key_set": self.api_key_hint is not None,
            "api_key_hint": self.api_key_hint,
            "on_site": self.on_site and not kind.vendor,
            "leaves_site": self.leaves_site,
            "timeout_s": self.timeout_s,
            "is_active": self.is_active,
            "tested_at": self.tested_at, "tested_ok": self.tested_ok,
            "tested_detail": self.tested_detail, "tested_ms": self.tested_ms,
            "tested_by": self.tested_by,
            "updated_at": self.updated_at, "updated_by": self.updated_by,
        }


def catalogue() -> list[dict[str, Any]]:
    return [{"id": k.id, "label": k.label, "recipient": k.recipient,
             "default_base_url": k.default_base_url, "needs_key": k.needs_key,
             "vendor": k.vendor, "models": list(k.models), "note": k.note}
            for k in KINDS.values()]


def _hint(key: str) -> str:
    """The last four characters: enough to tell two keys apart, and nothing a
    key can be rebuilt from. A short key shows none of itself."""
    return f"…{key[-4:]}" if len(key) >= 12 else "saved"


def _private_host(host: str) -> bool | None:
    """True for an address on this machine or a private network, False for a
    public one, None when the host is a name (which says nothing by itself)."""
    if host.lower() in ("localhost", "localhost.localdomain"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    return ip.is_loopback or ip.is_private


def clean_base_url(raw: str, *, kind: Kind, has_key: bool) -> str:
    """Validate the address requests are sent to.

    This is a URL the server will call with a secret attached, set by a
    person, so it is checked as one:

    - http or https only, a host, no user:password@, no query or fragment;
    - never the link-local range, where cloud metadata services live
      (169.254.169.254) - nothing an operator runs a model on is there;
    - a vendor's API is https, always;
    - a key is not sent over plain http to anything but this machine or a
      private address. A host NAME over http cannot be shown to be private,
      so with a key it needs https.

    Private addresses are allowed on purpose: a self-hosted model is on one.
    The client does not follow redirects, so the address checked here is the
    address called.
    """
    url = (raw or "").strip().rstrip("/")
    if not url:
        if not kind.default_base_url and not kind.vendor:
            raise ProviderError(
                "an address is needed, for example http://10.0.0.5:11434/v1")
        return ""
    if len(url) > MAX_URL:
        raise ProviderError(f"the address is longer than {MAX_URL} characters")
    if any(ord(c) < 33 for c in url):
        raise ProviderError("the address contains a space or a control character")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ProviderError("the address must start with http:// or https://")
    try:
        host, _port = parts.hostname, parts.port
    except ValueError as exc:
        raise ProviderError("the address has a port that is not a number") from exc
    if not host:
        raise ProviderError("the address has no host")
    if parts.username or parts.password:
        raise ProviderError("the address must not carry a user name or password; "
                            "use the API key field")
    if parts.query or parts.fragment:
        raise ProviderError("the address must not have a ? or # part")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (ip.is_link_local or ip.is_multicast or ip.is_unspecified):
        raise ProviderError("that address is not one a model server can be on")
    if parts.scheme == "http":
        if kind.vendor:
            raise ProviderError(f"{kind.label} is reached over https")
        if has_key and _private_host(host) is not True:
            raise ProviderError(
                "an API key over plain http is only sent to this machine or a "
                "private address; use https, or remove the key")
    return url


def clean(raw: dict[str, Any], current: Provider) -> Provider:
    """Validate a submitted form against what is stored, and return the result.

    `api_key` is write-only, as everywhere: absent keeps the stored one, an
    empty string removes it, anything else replaces it.
    """
    p = Provider(**{k: getattr(current, k) for k in Provider.__dataclass_fields__})

    kind_id = raw.get("kind", p.kind)
    if kind_id not in KINDS:
        raise ProviderError("choose one of the provider types listed")
    if p.id is not None and kind_id != current.kind:
        # A different API with the old key and address is a new provider.
        raise ProviderError("a provider's type cannot be changed; add a new one")
    p.kind = kind_id
    kind = KINDS[kind_id]

    name = " ".join(str(raw.get("name", p.name) or "").split())
    if not name:
        raise ProviderError("give it a name")
    if len(name) > MAX_NAME:
        raise ProviderError(f"the name is longer than {MAX_NAME} characters")
    if any(ord(c) < 32 or c in "<>" for c in name):
        raise ProviderError("the name contains a character that cannot be shown")
    p.name = name

    model = str(raw.get("model", p.model) or "").strip()
    if not model:
        raise ProviderError("a model name is needed")
    if len(model) > MAX_MODEL or not _MODEL.match(model):
        raise ProviderError(
            "that is not a model name: letters, digits and . _ - : / @ + only")
    p.model = model

    if "api_key" in raw:
        key = raw.get("api_key")
        if key in (None, ""):
            p.api_key, p.api_key_hint = None, None
        else:
            key = str(key).strip()
            if not key or len(key) > MAX_KEY or any(ord(c) < 33 or ord(c) > 126 for c in key):
                raise ProviderError("that is not an API key: no spaces, "
                                    f"at most {MAX_KEY} characters")
            p.api_key, p.api_key_hint = key, _hint(key)
    if kind.needs_key and p.api_key_hint is None:
        raise ProviderError(f"{kind.label} needs an API key")

    p.base_url = clean_base_url(str(raw.get("base_url", p.base_url) or ""),
                                kind=kind, has_key=p.api_key_hint is not None)

    # Only a self-hosted endpoint can be on site; a vendor's API never is.
    p.on_site = bool(raw.get("on_site", p.on_site)) and not kind.vendor

    try:
        p.timeout_s = int(raw.get("timeout_s", p.timeout_s))
    except (TypeError, ValueError) as exc:
        raise ProviderError("the timeout must be a number of seconds") from exc
    lo, hi = TIMEOUT_RANGE
    if not lo <= p.timeout_s <= hi:
        raise ProviderError(f"the timeout must be between {lo} and {hi} seconds")
    return p


def clean_connection(raw: dict[str, Any], current: Provider) -> Provider:
    """Validate only what reaching a provider needs - its kind, address and
    key - for a form that is not saved yet.

    The model field's list is asked of the provider while the form is still
    being filled in, so there is no name or model to validate. The address
    and key are checked exactly as a save checks them: this is the same
    outbound call with the same secret.
    """
    kind_id = raw.get("kind", current.kind)
    if kind_id not in KINDS:
        raise ProviderError("choose one of the provider types listed")
    if current.id is not None and kind_id != current.kind:
        raise ProviderError("a provider's type cannot be changed; add a new one")
    kind = KINDS[kind_id]
    p = Provider(id=current.id, kind=kind_id, base_url=current.base_url,
                 api_key=current.api_key, api_key_hint=current.api_key_hint,
                 timeout_s=min(current.timeout_s, 30))
    key = raw.get("api_key")
    if key not in (None, ""):
        key = str(key).strip()
        if not key or len(key) > MAX_KEY or any(ord(c) < 33 or ord(c) > 126 for c in key):
            raise ProviderError("that is not an API key: no spaces, "
                                f"at most {MAX_KEY} characters")
        p.api_key, p.api_key_hint = key, _hint(key)
    if kind.needs_key and not p.api_key:
        raise ProviderError(f"enter the {kind.label} API key to see its models")
    p.base_url = clean_base_url(str(raw.get("base_url", p.base_url) or ""),
                                kind=kind, has_key=bool(p.api_key))
    return p


def retest_needed(before: Provider, after: Provider, raw: dict[str, Any]) -> bool:
    """Whether a save changed what the last test was a test of."""
    return (before.base_url != after.base_url or before.model != after.model
            or "api_key" in raw)


# ------------------------------------------------------------------ store

_COLS = """id::text AS id, name, kind, base_url, model, api_key_secret, api_key_hint,
           on_site, timeout_s, is_active, tested_at, tested_ok, tested_detail,
           tested_ms, tested_by, updated_at, updated_by"""

_FIELDS = ("id", "name", "kind", "base_url", "model", "api_key_hint", "on_site",
           "timeout_s", "is_active", "tested_at", "tested_ok", "tested_detail",
           "tested_ms", "tested_by", "updated_at", "updated_by")


def _from_row(row: Any, *, with_key: bool) -> Provider:
    p = Provider(**{k: row[k] for k in _FIELDS})
    if with_key and row["api_key_secret"]:
        p.api_key = decrypt_secret(bytes(row["api_key_secret"])).get("api_key")
    return p


async def list_all(session: AsyncSession) -> list[Provider]:
    rows = (await session.execute(text(
        f"SELECT {_COLS} FROM llm_provider ORDER BY is_active DESC, lower(name)"
    ))).mappings().all()
    return [_from_row(r, with_key=False) for r in rows]


async def get(session: AsyncSession, provider_id: str, *,
              with_key: bool = False) -> Provider | None:
    row = (await session.execute(text(
        f"SELECT {_COLS} FROM llm_provider WHERE id = CAST(:id AS uuid)"),
        {"id": provider_id})).mappings().first()
    return _from_row(row, with_key=with_key) if row else None


async def active(session: AsyncSession, *, with_key: bool = False) -> Provider | None:
    """The provider the assistant uses, or None: the assistant is off."""
    row = (await session.execute(text(
        f"SELECT {_COLS} FROM llm_provider WHERE is_active"))).mappings().first()
    return _from_row(row, with_key=with_key) if row else None


async def name_taken(session: AsyncSession, name: str, *, except_id: str | None) -> bool:
    return (await session.execute(text("""
        SELECT 1 FROM llm_provider
         WHERE lower(name) = lower(:name)
           AND (CAST(:id AS uuid) IS NULL OR id <> CAST(:id AS uuid))
    """), {"name": name, "id": except_id})).first() is not None


async def insert(session: AsyncSession, p: Provider, actor: str) -> str:
    return (await session.execute(text("""
        INSERT INTO llm_provider (name, kind, base_url, model, api_key_secret,
                                  api_key_hint, on_site, timeout_s,
                                  created_by, updated_by)
        VALUES (:name, :kind, :base_url, :model, :secret, :hint, :on_site,
                :timeout_s, :actor, :actor)
        RETURNING id::text
    """), {"name": p.name, "kind": p.kind, "base_url": p.base_url, "model": p.model,
           "secret": encrypt_secret({"api_key": p.api_key}) if p.api_key else None,
           "hint": p.api_key_hint, "on_site": p.on_site, "timeout_s": p.timeout_s,
           "actor": actor})).scalar_one()


async def update(session: AsyncSession, p: Provider, actor: str, *,
                 key_changed: bool, retest: bool) -> None:
    """Write a changed provider. The caller owns the transaction and the audit.

    `retest` clears the last test AND takes the provider out of use: a
    provider in use whose address or model just changed is no longer the one
    that was tested, and the assistant must not start talking to it unseen.
    """
    params: dict[str, Any] = {
        "id": p.id, "name": p.name, "base_url": p.base_url, "model": p.model,
        "on_site": p.on_site, "timeout_s": p.timeout_s, "actor": actor}
    extra = ""
    if key_changed:
        params["secret"] = encrypt_secret({"api_key": p.api_key}) if p.api_key else None
        params["hint"] = p.api_key_hint
        extra += ", api_key_secret = :secret, api_key_hint = :hint"
    if retest:
        extra += (", tested_at = NULL, tested_ok = NULL, tested_detail = NULL,"
                  " tested_ms = NULL, tested_by = NULL, is_active = false")
    await session.execute(text(f"""
        UPDATE llm_provider
           SET name = :name, base_url = :base_url, model = :model,
               on_site = :on_site, timeout_s = :timeout_s,
               updated_at = now(), updated_by = :actor{extra}
         WHERE id = CAST(:id AS uuid)
    """), params)


async def record_test(session: AsyncSession, provider_id: str, *, ok: bool,
                      detail: str, ms: int, actor: str) -> None:
    """Write the result of a connection test.

    A provider in use that stops answering stays in use: the assistant says
    it cannot reach its model, which is true, and an administrator decides.
    Switching the assistant off behind their back, or to another provider,
    would be the surprise.
    """
    await session.execute(text("""
        UPDATE llm_provider
           SET tested_at = now(), tested_ok = :ok, tested_detail = :detail,
               tested_ms = :ms, tested_by = :actor
         WHERE id = CAST(:id AS uuid)
    """), {"id": provider_id, "ok": ok, "detail": detail[:500], "ms": ms, "actor": actor})


async def set_active(session: AsyncSession, provider_id: str | None) -> None:
    """Put one provider in use, or none (the assistant is off). Two
    statements in the caller's transaction: off first, so the partial unique
    index never sees two."""
    await session.execute(text("UPDATE llm_provider SET is_active = false WHERE is_active"))
    if provider_id is not None:
        await session.execute(text(
            "UPDATE llm_provider SET is_active = true WHERE id = CAST(:id AS uuid)"),
            {"id": provider_id})


async def delete(session: AsyncSession, provider_id: str) -> None:
    await session.execute(text(
        "DELETE FROM llm_provider WHERE id = CAST(:id AS uuid)"), {"id": provider_id})
