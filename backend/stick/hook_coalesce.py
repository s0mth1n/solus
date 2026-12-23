"""A burst of hook deliveries for one name becomes one turn (row 46, #148).

The mechanism is Hermes' (gateway/platforms/webhook_coalesce.py): a provider
that retries a delivery, or a busy repo that pushes four times while the agent
is reading the first, is one event as far as the owner is concerned. Their
window and their one-turn-per-source rule are the parts worth taking; the
dedupe is not, because ours already keys on the digest of the signed body.

WHERE THIS SITS IS THE POINT. hook.HookServer verifies the signature, the
timestamp, the rate limit and the dedupe before it calls its on_event, so
nothing reaches this queue until it has been proved to come from the sender.
Coalescing a stranger's body with a real delivery would be a way to have
unsigned text ride into a turn, and putting the queue after the checks is what
makes that impossible rather than merely unlikely.

BOUNDED, AND HONEST WHEN FULL. The queue holds HOOK_COALESCE_QUEUE deliveries
across all names. A delivery that does not fit is refused, and the server turns
that refusal into a 503 that is NOT recorded as seen, so the provider's retry
is a fresh delivery rather than a duplicate of one we dropped. A batch is
capped at HOOK_COALESCE_MAX_BATCH so one turn cannot grow without bound.

WHAT A COALESCED TURN GIVES UP. A delivery is acknowledged as soon as it is
queued, so a crash between the ack and the flush loses that batch; the
alternative - holding the response open for the window - would make every
sender wait and time out instead. The window is seconds, the queue is bounded,
and a lost batch is a lost notification, not a lost instruction.
"""

from __future__ import annotations

import asyncio

HOOK_COALESCE_WINDOW = 2.0      # seconds a batch waits for company
HOOK_COALESCE_MAX_BATCH = 25    # deliveries one turn may carry
HOOK_COALESCE_QUEUE = 200       # deliveries the queue holds before refusing


class Coalescer:
    """One queue, one window, one turn per name per window."""

    def __init__(self, deliver, window: float = HOOK_COALESCE_WINDOW,
                 max_batch: int = HOOK_COALESCE_MAX_BATCH,
                 queue: int = HOOK_COALESCE_QUEUE):
        self.deliver = deliver
        self.window = max(0.01, float(window))
        self.max_batch = max(1, int(max_batch))
        self.queue = max(1, int(queue))
        self._pending: dict = {}
        self._count = 0
        self._wake = None
        self._task = None
        self._closed = False

    # ---- the queue ----

    @property
    def pending(self) -> int:
        """How many deliveries are waiting, across every name."""
        return self._count

    def add(self, name: str, turn: dict) -> bool:
        """Queue one delivery. False means the queue is full: refuse it.

        A caller that gets False must not record the delivery: a 503 asks the
        sender to retry, and a retry marked duplicate would vanish."""
        if self._count >= self.queue:
            return False
        name = str(name or "hook")
        self._pending.setdefault(name, []).append(turn)
        self._count += 1
        if len(self._pending[name]) >= self.max_batch:
            # a full batch goes now rather than growing one turn without end
            self._signal()
        return True

    def _signal(self) -> None:
        if self._wake is not None:
            self._wake.set()

    # ---- the timer ----

    def start(self) -> None:
        """Begin flushing on the window. Safe to call twice."""
        if self._task is not None and not self._task.done():
            return
        self._closed = False
        if self._wake is None:
            self._wake = asyncio.Event()
        self._task = asyncio.get_running_loop().create_task(
            self._coalesce_window_loop())

    async def _coalesce_window_loop(self) -> None:
        while not self._closed:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.window)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                return
            if self._wake is not None:
                self._wake.clear()
            await self.flush()

    # ---- delivery ----

    async def flush(self, name: str | None = None) -> int:
        """Send the pending batch (for one name, or every name) now.

        Returns how many turns were delivered. A delivery that raises is
        logged and dropped: the sender was already answered 200, so there is
        nobody left to ask for a retry."""
        names = [name] if name is not None else list(self._pending)
        sent = 0
        for got in names:
            batch = self._pending.pop(got, [])
            self._count -= len(batch)
            if not batch:
                continue
            try:
                await self.deliver(got, batch)
                sent += 1
            except Exception as e:      # noqa: BLE001 - already acknowledged
                print(f"[hook] coalesced batch failed: {type(e).__name__}: "
                      f"{str(e)[:120]}", flush=True)
        return sent

    async def aclose(self) -> None:
        """Flush what is queued, then stop the timer."""
        self._closed = True
        if self._wake is not None:
            self._wake.set()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):   # noqa: BLE001
                pass
        await self.flush()
