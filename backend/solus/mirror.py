"""Mirror every outbound Telegram action to the app's event stream.

The agent keeps talking to one `tg` object. When the app API is on, `tg`
is wrapped so replies, reactions and files also land in the app outbox.
Messages that came from the app carry negative ids and have no Telegram
message to react to, so those reactions go to the app only."""

from __future__ import annotations

import contextvars
import os

from .visible import strip_placeholders

# where the current turn's output belongs: True when the owner wrote in
# the app. Set per task, so overlapping turns never share it.
_APP_ORIGIN: contextvars.ContextVar = contextvars.ContextVar(
    "solus_app_origin", default=False)


class MirrorTG:
    def __init__(self, real, api):
        self._real = real
        self._api = api

    def __getattr__(self, name):
        return getattr(self._real, name)

    def _emit(self, type_, **kw):
        try:
            self._api.emit(type_, **kw)
        except Exception:
            pass        # the app stream must never break a Telegram send

    async def send(self, text, reply_to=None, buttons=None):
        text = strip_placeholders(text)
        if buttons is None:
            # the app stream is a second transport: the rules that every
            # message passes belong here too, or an app-only run sends
            # "that, researching" straight through (live 12-10)
            from .telegram import outgoing_text
            text = outgoing_text(text)
        if not text and buttons is None:
            return 0
        if reply_to is not None and reply_to < 0:
            # the owner wrote in the app: the answer stays in the app
            _APP_ORIGIN.set(True)
            if buttons is None:
                self._emit("reply", text=text)
            else:
                # a buttons message answering an app turn is an approval
                # the app must show, never a silent drop
                self._emit("approval", text=text,
                           buttons=[str(b[0]) for b in buttons])
            return 0
        _APP_ORIGIN.set(False)
        if buttons is None:
            self._emit("reply", text=text)
        mid = await self._real.send(text, reply_to=reply_to,
                                    buttons=buttons)
        # the emit already delivered to the app: a falsy real id (NullTG
        # returns 0) is not a failure. Callers retry on a falsy mid (the
        # boot notice sent 5 copies to app_outbox this way).
        return mid if mid else -1

    async def edit_message(self, message_id, text, **kw):
        """An in-place edit is a message the app cannot see (main 12-17).

        The app stream mirrors sends, and an edit has no event of its own, so
        a progress line that Telegram updates in the same bubble stayed
        "researching" in the app for the whole run. A caller that means the
        new words to be read passes progress=True; anything else - a card
        being closed, an approval redrawn - is a state change with its own
        events and is not echoed into the chat as text."""
        if kw.pop("progress", False):
            try:
                from .telegram import outgoing_text
                self._emit("progress", text=outgoing_text(text),
                           mid=str(message_id))
            except Exception:      # noqa: BLE001 - the stream never blocks
                pass
        return await self._real.edit_message(message_id, text, **kw)

    async def say_raw(self, text, reply_to=None):
        """A line that must arrive as written, and that the app must see too:
        an edit has no event of its own, so without this the app keeps showing
        the card as it was while the phone is told it is closed (main 12-17)."""
        self._emit("reply", text=str(text))
        return await self._real.say_raw(text, reply_to=reply_to)

    async def send_document(self, path, caption="", name=None):
        if not path or not os.path.basename(str(path)):
            # never emit an empty file entry (dogfood run10 D2)
            return None
        self._emit("file", text=caption or None, file=_file(path))
        if _APP_ORIGIN.get():
            return None
        if name:
            # the readable name is file-delivery's (12-16); a channel that
            # predates it takes the path alone rather than a TypeError
            return await self._real.send_document(path, caption, name=name)
        return await self._real.send_document(path, caption)

    async def send_photo(self, path, caption="", *a, **k):
        if not path or not os.path.basename(str(path)):
            return None
        self._emit("file", text=caption or None, file=_file(path))
        if _APP_ORIGIN.get():
            return None
        return await self._real.send_photo(path, caption, *a, **k)

    async def send_voice(self, audio, ext="ogg", caption="", reply_to=None):
        if (reply_to is not None and reply_to < 0) or _APP_ORIGIN.get():
            return False        # app turns are answered in text
        ok = await self._real.send_voice(audio, ext, caption, reply_to)
        if ok:
            self._emit("reply", text=caption)   # the app shows the words
        return ok

    async def react(self, message_id, emoji="\U0001f440"):
        # the reaction belongs to the owner's message, never to an agent
        # bubble: name it by its /v1/history id
        hid = None
        try:
            hid = self._api.history_id_of(message_id)
        except Exception:
            pass
        self._emit("react", emoji=emoji, target="user", msg_id=hid)
        if message_id is not None and message_id < 0:
            return None
        return await self._real.react(message_id, emoji)

    async def file_bytes(self, file_id):
        if isinstance(file_id, str) and file_id.startswith("app:"):
            with open(file_id[4:], "rb") as f:
                return f.read()
        return await self._real.file_bytes(file_id)


def _file(path: str) -> dict:
    import mimetypes
    name = os.path.basename(path)
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    return {"name": name, "mime": mime, "url": "/v1/file/" + name}
