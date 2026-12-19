"""Opt-in Telegram userbot: a second identity that sends as the owner himself.

Why this file (row 126). Solus talks through a bot token
(`telegram_token_env`, solus/telegram.py). Some products log in as the owner
with a user session (MTProto) so a message comes from his own name and can
reach chats a bot cannot. Driving a user account with automation is against
Telegram's terms in the way that gets accounts limited or banned, and the
account at risk is his. So this is off unless he turns it on, and when it is
on it is fenced:

  * its own identity: its own config block (`userbot:`) and its own session
    file under the data dir. It never reads the bot token, the token file or
    the bot's onboarding file, and config refuses a session path that points
    at any of them.
  * every send is a mutation performed as him, so every send goes through an
    approval card first. Nothing reaches the client before his tap.
  * it never posts in a group the bot is not already in, and never DMs a
    person his account has not already written to. Both are refused by name,
    before a card is shown.
  * the account's own rate limit wins: the first flood-wait stops the send,
    is reported with the wait Telegram asked for, and is never retried. Every
    send is refused until that wait has passed.
  * one line turns it off without a restart: `touch <data>/userbot.off`.
    Every send checks the switch, before the card and again after the tap.

What is NOT here. There is no MTProto library in requirements and this file
does not add one: the user-session client sits behind `UserClient`, and the
agent only builds one when a factory has been installed with
`set_client_factory`. With no factory, `register()` says so once and returns
None. Choosing and installing a real client is the owner's call, after he has
accepted the ban risk; the tests drive a fake client only.
"""

from __future__ import annotations

import os
import time
from typing import Awaitable, Callable, Iterable, Protocol

# The no-restart off switch: a file in the data dir. Its presence alone
# disables every send; deleting it turns sends back on (the config flag still
# has to be on and the client still built).
DISABLE_FILE = "userbot.off"


class FloodWait(Exception):
    """The account's own rate limit: Telegram asked us to wait `seconds`.

    A real adapter turns its library's flood error into this. `flood_seconds`
    also recognises the common library shapes (an exception class whose name
    says FloodWait, with the wait on `.seconds` or `.value`) so an adapter
    that lets one through is still stopped, not retried."""

    def __init__(self, seconds: float):
        super().__init__(f"flood wait {seconds}s")
        self.seconds = float(seconds)


def flood_seconds(exc: BaseException) -> float | None:
    """The wait a flood error asks for, or None when it is not one."""
    if isinstance(exc, FloodWait):
        return exc.seconds
    if "floodwait" in type(exc).__name__.lower().replace("_", ""):
        for attr in ("seconds", "value", "x"):
            v = getattr(exc, attr, None)
            if isinstance(v, (int, float)):
                return float(v)
        return 0.0
    return None


class UserClient(Protocol):
    """The user-session client the userbot drives. A real one would wrap an
    MTProto library logged in with the session file; tests pass a fake."""

    async def send_message(self, chat_id: int, text: str) -> int:
        """Send `text` to `chat_id` as the owner; return the message id.
        Raise FloodWait (or the library's flood error) on a flood wait."""

    async def spoke_to(self, user_id: int) -> bool:
        """True only when his own account has already sent at least one
        message to this person in a private chat."""

    async def close(self) -> None:
        """Drop the session."""


# (session_path) -> UserClient. None until something installs one; nothing in
# the repo does, so a deploy with the flag on still builds no client.
_FACTORY: Callable[[str], UserClient] | None = None


def set_client_factory(factory: Callable[[str], UserClient] | None) -> None:
    global _FACTORY
    _FACTORY = factory


def switch_path(data_dir: str) -> str:
    return os.path.join(data_dir, DISABLE_FILE)


def switched_off(data_dir: str) -> bool:
    """True when the off file is there, and also when it cannot be told: a
    switch that cannot be read counts as off, never as on."""
    try:
        os.stat(switch_path(data_dir))
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def disable(data_dir: str) -> str:
    """Turn sends off now, no restart: the same as `touch <data>/userbot.off`.
    Returns the switch path."""
    p = switch_path(data_dir)
    with open(p, "a", encoding="utf-8"):
        pass
    return p


def enable(data_dir: str) -> None:
    try:
        os.remove(switch_path(data_dir))
    except FileNotFoundError:
        pass


def is_group(chat_id: int) -> bool:
    """Telegram ids: people are positive, groups and channels negative."""
    return int(chat_id) < 0


def _refused(reason: str, said: str, **kw) -> dict:
    return {"ok": False, "reason": reason, "said": said, **kw}


class UserBot:
    """Sends as the owner, one approved message at a time."""

    def __init__(self, client: UserClient, data_dir: str,
                 ask: Callable[[int, str], Awaitable[bool]],
                 bot_chats: Callable[[], Iterable[int]],
                 clock: Callable[[], float] = time.time,
                 trace: Callable[..., None] | None = None):
        self.client = client
        self.data_dir = data_dir
        self._ask = ask
        self._bot_chats = bot_chats
        self._clock = clock
        self._trace = trace or (lambda *a, **k: None)
        self.flood_until = 0.0

    def _blocked(self) -> dict | None:
        if switched_off(self.data_dir):
            return _refused("disabled",
                            "The userbot is switched off (userbot.off in the "
                            "data dir), so nothing was sent from his account.")
        left = self.flood_until - self._clock()
        if left > 0:
            return _refused("flood_wait",
                            f"Telegram asked his account to wait {int(left)}s "
                            "more, so nothing was sent.", wait_s=left)
        return None

    async def send(self, chat_id: int, text: str) -> dict:
        """Send `text` to `chat_id` from his own account. Returns a result
        dict: ok True with the message id, or ok False with a reason code and
        a sentence saying why nothing went."""
        try:
            chat_id = int(chat_id)
        except (TypeError, ValueError):
            return _refused("bad_chat", f"{chat_id!r} is not a chat id, so "
                            "nothing was sent and no card was shown.")
        text = str(text or "")
        if not text.strip():
            return _refused("empty", "There were no words to send.")
        stop = self._blocked()
        if stop is not None:
            self._trace("userbot_refused", chat=chat_id, why=stop["reason"])
            return stop
        if is_group(chat_id):
            joined = {int(c) for c in (self._bot_chats() or ())}
            if chat_id not in joined:
                self._trace("userbot_refused", chat=chat_id,
                            why="bot_not_in_chat")
                return _refused(
                    "bot_not_in_chat",
                    f"The bot is not in chat {chat_id}, so his account will "
                    "not post there. Nothing was sent and no card was shown.")
        else:
            try:
                spoke = bool(await self.client.spoke_to(chat_id))
            except Exception as e:      # noqa: BLE001 - unknown means no
                self._trace("userbot_refused", chat=chat_id,
                            why="spoke_to_error", err=type(e).__name__)
                spoke = False
            if not spoke:
                self._trace("userbot_refused", chat=chat_id,
                            why="never_spoke")
                return _refused(
                    "never_spoke",
                    f"His account has never written to {chat_id}, so it will "
                    "not DM them. Nothing was sent and no card was shown.")
        try:
            granted = bool(await self._ask(chat_id, text))
        except Exception as e:          # noqa: BLE001 - no card, no send
            # a card that could not be put up (too long, no target, a
            # transport error) is not a yes, and it must not raise into the
            # caller's turn either
            self._trace("userbot_card_failed", chat=chat_id,
                        err=type(e).__name__)
            return _refused("card_failed",
                            f"The approval card could not be shown "
                            f"({type(e).__name__}), so nothing was sent.")
        if not granted:
            self._trace("userbot_denied", chat=chat_id)
            return _refused("denied", "He said no to the card, so nothing "
                            "was sent from his account.")
        # the card can wait a long time: the switch or a flood hold that came
        # in meanwhile still wins over the tap
        stop = self._blocked()
        if stop is not None:
            self._trace("userbot_refused", chat=chat_id, why=stop["reason"])
            return stop
        try:
            mid = await self.client.send_message(chat_id, text)
        except Exception as e:          # noqa: BLE001 - classified below
            wait = flood_seconds(e)
            if wait is not None:
                # the first flood wait stops it: no retry, and every send is
                # held until the account's own wait has passed
                self.flood_until = self._clock() + wait
                self._trace("userbot_flood_wait", chat=chat_id, wait_s=wait)
                return _refused(
                    "flood_wait",
                    f"Telegram told his account to wait {int(wait)}s. The "
                    "send was stopped, not retried.", wait_s=wait)
            self._trace("userbot_send_error", chat=chat_id,
                        err=type(e).__name__)
            return _refused("error", f"The send failed ({type(e).__name__}); "
                            "it was not retried.")
        self._trace("userbot_sent", chat=chat_id)
        return {"ok": True, "message_id": mid}

    async def close(self) -> None:
        try:
            await self.client.close()
        except Exception:               # noqa: BLE001 - closing is best effort
            pass


def _bot_chats_of(store) -> Callable[[], list[int]]:
    """Groups the bot is in now: seen by the bot and not left."""
    def chats() -> list[int]:
        try:
            return [int(g["chat_id"]) for g in store.groups_all()
                    if not g.get("left_at")]
        except Exception:               # noqa: BLE001 - unknown means none
            return []
    return chats


def _ask_of(app) -> Callable[[int, str], Awaitable[bool]]:
    """Every send goes through the agent's own approval card, quoted as the
    exact words, naming the chat, as a message sent as him."""
    async def ask(chat_id: int, text: str) -> bool:
        return await app._ask_approval(
            app._new_request_id(), text, "", kind="send",
            label=f"message from your own Telegram account to {chat_id}",
            wants="Send this from your own account (not the bot)",
            needs=("target",), target=str(chat_id), park_front=True)
    return ask


def register(app, factory: Callable[[str], UserClient] | None = None
             ) -> UserBot | None:
    """Build the userbot for an agent, or return None and say why once.

    Nothing is constructed unless userbot.enabled is true AND a session path
    is set AND a client factory exists. Never raises: a second identity that
    cannot run must not take the agent down."""
    cfg = app.cfg
    if not getattr(cfg, "userbot_on", False):
        return None
    session = getattr(cfg, "userbot_session_path", "") or ""
    if not session:
        print("[userbot] not started: no session path (userbot.session)",
              flush=True)
        return None
    make = factory or _FACTORY
    if make is None:
        print("[userbot] not started: no user-session client is installed "
              "(no MTProto library ships with Solus)", flush=True)
        return None
    try:
        client = make(session)
    except Exception as e:              # noqa: BLE001
        print(f"[userbot] not started: client failed ({type(e).__name__})",
              flush=True)
        return None
    trace = getattr(app, "trace", None)
    ub = UserBot(client, cfg.data_dir, ask=_ask_of(app),
                 bot_chats=_bot_chats_of(app.store), trace=trace)
    print("[userbot] ready: every send needs a card; "
          f"touch {switch_path(cfg.data_dir)} to switch it off", flush=True)
    return ub
