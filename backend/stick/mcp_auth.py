"""MCP OAuth: the official SDK's client provider, wired to what Solus has.

The protocol work is not ours. `mcp.client.auth.OAuthClientProvider` does the
protected-resource and authorization-server discovery, dynamic client
registration, PKCE, the code exchange and refresh. What is ours is the three
things it asks a host to supply, and this module supplies them the Solus way:

- a `TokenStorage` that keeps the token and the registered client in
  `stick/secrets.py`, so an MCP server's token is a model-blind secret with a
  host list, exactly like the Google ones;
- a `redirect_handler` that hands the authorization URL to the owner through
  the chat, and a `callback_handler` that waits for the code he pastes back -
  the same handshake as the Google consent link;
- nothing else. No PKCE, no state, no discovery code lives here.

If the SDK is not installed, `lib()` returns None and the caller refuses in one
sentence instead of importing halfway.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from urllib.parse import urlparse

from . import secrets

# the code the owner pastes is a credential for that moment: registered for
# redaction the instant it arrives, exactly as the Google one is
from . import redact

NAME = "mcp"

# a connect in progress, by server name: the URL to send him and the future
# his code resolves
_PENDING: dict = {}


def lib():
    """The `mcp` package, or None when it is not installed."""
    try:
        import mcp  # noqa: F401
        import mcp.client.auth  # noqa: F401
        import mcp.client.streamable_http  # noqa: F401
    except Exception:
        return None
    return True


def missing_reason() -> str:
    return ("MCP OAuth needs the official MCP SDK on this box and it is not "
            "installed: pip install 'mcp>=2.3'. Nothing else is required - "
            "the SDK does the protocol and this module only supplies the "
            "token store and the two chat hand-offs.")


def _secret_names(server: str) -> tuple:
    safe = "".join(c if c.isalnum() else "_" for c in server)[:24] or "server"
    return f"MCP_{safe}_TOKEN", f"MCP_{safe}_CLIENT"


def _hosts(server_url: str) -> list:
    host = urlparse(server_url or "").hostname or ""
    return [host] if host else []


def pin_of(credential: str) -> str:
    """The pin for a credential: its sha256, hex. What the box keeps for a
    pinned identity is this and never the credential itself - the same hash
    pin McpManager holds for an approved mcp.json. Used for agent-to-agent
    peers (stick/a2a.py), which are named and bound the way a server is
    here: a name the owner gave it, and a credential tied to that name."""
    return hashlib.sha256(str(credential or "").encode("utf-8")).hexdigest()


def pin_matches(pin: str, credential: str) -> bool:
    """Whether a presented credential is the one that was pinned. Constant
    time, and an empty pin or credential never matches."""
    pin = str(pin or "").strip().lower()
    if not pin or not credential:
        return False
    return hmac.compare_digest(pin_of(credential).encode(), pin.encode())


def _storage_class():
    """The SDK's TokenStorage, bound to secrets.py. Built lazily so a box
    without the SDK can still import this module."""
    from mcp.client.auth import TokenStorage
    from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

    class SecretTokenStorage(TokenStorage):
        """Tokens and the registered client, in the encrypted store.

        `secrets.save` is write-only: nothing here can read a value back out
        of the store, so a token is loaded through `secrets.resolve` at the
        moment it is used and never held in a listing.
        """

        def __init__(self, server_url: str, server: str):
            self.server_url = server_url
            self.tok_name, self.cli_name = _secret_names(server)
            self.hosts = _hosts(server_url)

        def _load(self, name: str):
            try:
                return secrets.resolve("{{secret:%s}}" % name, self.server_url)
            except Exception:
                return ""

        async def get_tokens(self):
            raw = self._load(self.tok_name)
            if not raw:
                return None
            try:
                return OAuthToken.model_validate_json(raw)
            except Exception:
                return None

        async def set_tokens(self, tokens) -> None:
            secrets.save(self.tok_name, tokens.model_dump_json(), self.hosts)

        async def get_client_info(self):
            raw = self._load(self.cli_name)
            if not raw:
                return None
            try:
                return OAuthClientInformationFull.model_validate_json(raw)
            except Exception:
                return None

        async def set_client_info(self, info) -> None:
            secrets.save(self.cli_name, info.model_dump_json(), self.hosts)

    return SecretTokenStorage


def provider(cfg, say=None, ask=None):
    """An OAuthClientProvider for one server.

    `say(text)` delivers the authorization URL to the owner; `ask()` returns
    the code he pasted. Both default to the pending-connect registry, so a
    chat command can start the flow and a later message can finish it.
    """
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import OAuthClientMetadata
    from pydantic import AnyUrl

    storage = _storage_class()(cfg.url, cfg.name)

    async def redirect_handler(auth_url: str) -> None:
        _PENDING[cfg.name] = {"url": auth_url,
                              "future": asyncio.get_running_loop()
                              .create_future()}
        if say is not None:
            await say(f"Open this link and approve access for {cfg.name}. "
                      f"Then paste the code from the address bar back to me:"
                      f"\n{auth_url}")

    async def callback_handler():
        from mcp.client.auth import AuthorizationCodeResult
        pend = _PENDING.get(cfg.name) or {}
        fut = pend.get("future")
        code = ""
        if ask is not None:
            code = await ask()
        elif fut is not None:
            code = await fut
        code = str(code or "").strip()
        if code:
            redact.register_secret(code)
        return AuthorizationCodeResult(code=code, state=None, iss=None)

    return OAuthClientProvider(
        server_url=cfg.url,
        client_metadata=OAuthClientMetadata(
            client_name="Solus",
            redirect_uris=[AnyUrl("http://localhost:3000/callback")],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
        ),
        storage=storage,
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
    )


def pending(server: str) -> dict:
    return _PENDING.get(server) or {}


def take_code(server: str, code: str) -> bool:
    """Finish a connect with the code the owner pasted."""
    pend = _PENDING.get(server) or {}
    fut = pend.get("future")
    if fut is None or fut.done():
        return False
    code = str(code or "").strip()
    if not code:
        return False
    redact.register_secret(code)
    fut.set_result(code)
    return True


def forget(server: str) -> None:
    _PENDING.pop(server, None)
