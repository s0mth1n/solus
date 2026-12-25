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
    "stick_app_origin", default=False)


class MirrorTG:
    def __init__(self, real, api):
        self._real = real
        self._api = api

    def __getattr__(self, name):
        return getattr(self._real, name)

    def _ledger_store(self):
        """The store that owns the delivery ledger, or None.

        The app leg has no transport of its own, so it borrows the real one's
        store. A wrapper built without one records nothing rather than raising
        into a send."""
        store = getattr(self._real, "_store", None)
        if store is None:
            store = self.__dict__.get("_store")
        return store

    def _ledger_open(self, kind: str, text: str) -> int | None:
        """A row for this send, written before it happens.

        THE APP LEG IS A SEND PATH AND IT HAD NO ROW (main 12-19). Live, task
        55's answer went to his app at 04:35:21 - the trace has `deliver_step
        step "send" len 2 head "Hi"` and then `step "sent"` - and the
        delivery ledger has nothing between 04:06 and 04:36:23. The row is
        written by the real transport's own obligation code, which this branch
        never reaches: an app-origin reply is answered by the app alone. So the
        one leg that reaches him when he writes in the app was invisible to the
        ledger that answers "was he told?", and the sweep read a send that
        happened as a send that never began."""
        store = self._ledger_store()
        if store is None:
            return None
        summary = (str(text or "").strip().split("\n")[0][:120]
                   or "(app message)")
        try:
            return store.delivery_add("app", kind, summary)
        except Exception:       # noqa: BLE001 - never block a send
            return None

    def _ledger_settle(self, did, landed: bool, error: str = "") -> None:
        """Say how the send ended. A refused send is recorded as refused, not
        as sent: a row that says sent for a line the app never took is the same
        defect wearing the other coat."""
        store = self._ledger_store()
        if not did or store is None:
            return
        try:
            if landed:
                store.delivery_sent(did)
            else:
                store.delivery_attempt(did,
                                       error or "the app did not take it",
                                       None)
        except Exception:       # noqa: BLE001 - never block a send
            pass

    def _emit(self, type_, **kw) -> bool:
        """True when the app took the event, False when it did not.

        The answer is kept because the two legs are two facts (12-18): the app
        taking a line and the real transport taking it are different things,
        and a caller that has to know whether HE was told needs both.
        """
        try:
            self._api.emit(type_, **kw)
            return True
        except Exception:
            return False    # the app stream must never break a Telegram send

    # WHICH LEG TOOK THE LAST SEND (12-18). `send` used to answer with one
    # number and had to lie in one of the two directions: a refused Telegram
    # send came back as -1 ("the emit already delivered to the app"), which
    # _went_ok read as True, so a caller believed he had been told when only
    # the app had the line - the made-up-id shape _went_ok's own docstring
    # warns about, one layer below it. The return value still answers "what id
    # does a caller edit", and this says what each leg did.
    last_legs: dict = {}

    async def send(self, text, reply_to=None, buttons=None):
        text = strip_placeholders(text)
        if buttons is None:
            # the app stream is a second transport: the rules that every
            # message passes belong here too, or an app-only run sends
            # "that, researching" straight through (live 12-10)
            from .telegram import outgoing_text
            text = outgoing_text(text)
        if not text and buttons is None:
            self.last_legs = {"app": False, "real": False, "reaches": ""}
            return 0
        if reply_to is not None and reply_to < 0:
            # the owner wrote in the app: the answer stays in the app
            _APP_ORIGIN.set(True)
            # THE ROW EXISTS BEFORE THE SEND, on this leg too (main 12-19)
            _did = self._ledger_open("card" if buttons is not None else "text",
                                     text)
            if buttons is None:
                _app = self._emit("reply", text=text)
            else:
                # a buttons message answering an app turn is an approval
                # the app must show, never a silent drop
                _app = self._emit("approval", text=text,
                                  buttons=[str(b[0]) for b in buttons])
            self._ledger_settle(_did, bool(_app),
                                "the app stream did not take it")
            # his own app turn: the app is the only leg this line has, and it
            # is the leg that reaches him
            # HE WROTE IN THE APP, SO THE APP IS THE LEG THAT REACHES HIM
            # (12-18). This path returns 0 by design - there is no transport
            # id to give - and that 0 was read as "nothing went out" by
            # _went_ok, because MirrorTG does not declare has_message_ids and
            # so counted as a transport that reports ids. On the box that made
            # a delivered app line look undelivered and the ack sweep repeated
            # it every 20-40 seconds. `reaches` says which leg this send was
            # for, so the caller asks the right one.
            self.last_legs = {"app": bool(_app), "real": False,
                              "reaches": "app"}
            return 0
        _APP_ORIGIN.set(False)
        _app = True
        if buttons is None:
            _app = self._emit("reply", text=text)
        mid = await self._real.send(text, reply_to=reply_to,
                                    buttons=buttons)
        # A REAL TRANSPORT WITH NO IDS (NullTG, app-only) LEAVES THE APP AS THE
        # LEG THAT REACHES HIM (12-18): there is nothing else, and a falsy real
        # answer must not read as a line that never arrived.
        _real_ids = bool(getattr(self._real, "has_message_ids", True))
        self.last_legs = {"app": bool(_app), "real": bool(mid),
                          "reaches": "real" if _real_ids else "app"}
        if mid:
            return mid
        # A REFUSED REAL SEND IS A REFUSAL (12-18). The old line here returned
        # -1 whenever the real id was falsy, on the reasoning that the app
        # already had the line. That is true of the app and false of him: -1 is
        # truthy, _went_ok(-1) is True, and a caller recorded "he was told"
        # about a send the real transport refused. Falsy is the answer, except
        # for a real transport that genuinely reports no ids at all (NullTG),
        # where the app IS the front door and callers must not retry a line
        # that did arrive - that is the five-copies-to-app_outbox shape.
        if not bool(getattr(self._real, "has_message_ids", True)):
            return -1
        return 0

    async def send_proactive(self, text, skip_chat=None, trace=None, **kw):
        """A notice nobody asked for goes to the app as well as the transport.

        THE FALLBACK WAS HALF A FALLBACK (12-19). This method did not exist
        here, so `__getattr__` handed the call straight to the real transport
        and the app leg was never emitted. On a box whose front door is the
        app, a blocked report "delivered by the notice route" reached Telegram
        and left the conversation he was reading empty - which is how the same
        live defect had a second way to stay silent. A notice is a front-door
        message like any other, and the legs are recorded so the caller can
        ask which leg took it (`_legs_said` reads them immediately after).
        """
        from .telegram import outgoing_text
        _app = self._emit("proactive",
                          text=outgoing_text(strip_placeholders(text)))
        n = await self._real.send_proactive(text, skip_chat=skip_chat,
                                            trace=trace, **kw)
        _real_ids = bool(getattr(self._real, "has_message_ids", True))
        if _app:
            # the app took it, so the app is a leg that reaches him
            self.last_legs = {"app": True, "real": bool(n), "reaches": "app"}
        else:
            self.last_legs = {"app": False, "real": bool(n),
                              "reaches": "real" if _real_ids else "app"}
        return n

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
