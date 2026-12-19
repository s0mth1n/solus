package dev.solus.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull

class ReplyDraftTest {
    private var seq = 0L
    private fun ev(type: String, text: String? = null) = AgentEvent(seq = ++seq, type = type, text = text)

    @Test fun deltasBuildTheDraftAsTheyLand() {
        // The shape agent._chat's _on_delta emits: {"type":"delta","text": <one provider chunk>}.
        val d = ReplyDraft()
        d.apply(ev("turn_start"))
        d.apply(ev("delta", "Hel"))
        assertEquals("Hel", d.text)
        d.apply(ev("delta", "lo **wor"))
        assertEquals("Hello **wor", d.text)
    }

    @Test fun theReplyReplacesTheDraft() {
        val d = ReplyDraft()
        d.apply(ev("delta", "Hello wor"))
        assertNull(d.apply(ev("reply", "Hello world.")))
        assertEquals("", d.text)
    }

    @Test fun toolCallsAndProgressPauseTheDraftWithoutLosingIt() {
        // "Deltas can pause while tools run and resume after" (APP_INTERFACE.md).
        val d = ReplyDraft()
        d.apply(ev("delta", "Let me look. "))
        d.apply(AgentEvent(seq = ++seq, type = "tool_call", name = "browser_open", ok = true))
        d.apply(ev("progress", "opening"))
        d.apply(ev("proactive", "Reminder: water"))
        d.apply(ev("delta", "Found it."))
        assertEquals("Let me look. Found it.", d.text)
    }

    @Test fun aStoppedTurnKeepsItsPartialTextAsAFinishedBubble() {
        // POST /v1/stop: the partial is kept in history and no reply follows, so the app keeps it too.
        val d = ReplyDraft()
        d.apply(ev("delta", "The first three steps are"))
        assertEquals("The first three steps are", d.apply(AgentEvent(seq = ++seq, type = "stop")))
        assertEquals("", d.text)
        assertNull(d.apply(ev("turn_end")))
    }

    @Test fun aStopWithNothingDraftedKeepsNothing() {
        val d = ReplyDraft()
        assertNull(d.apply(ev("stop")))
        d.apply(ev("delta", "  "))
        assertNull(d.apply(ev("stop")))
    }

    @Test fun aTurnThatEndsWithoutAReplyLeavesNoGhost() {
        // An error or a hand-off to a task ends the turn with no reply: drafts are never final.
        val d = ReplyDraft()
        d.apply(ev("delta", "I'll start a task for"))
        assertNull(d.apply(ev("turn_end")))
        assertEquals("", d.text)
    }

    @Test fun aNewTurnNeverContinuesALostDraft() {
        // The previous turn's end fell out of the outbox: its leftovers must not prefix the next answer.
        val d = ReplyDraft()
        d.apply(ev("delta", "old half"))
        d.apply(ev("turn_start"))
        d.apply(ev("delta", "new"))
        assertEquals("new", d.text)
    }

    @Test fun deltasParseOffTheWire() {
        val r = SseReader()
        r.feed("id: 12")
        r.feed("""data: {"seq":12,"type":"delta","text":"chunk ","ts":1734600000.5,"msg_id":7}""")
        val e = r.feed("")!!
        val d = ReplyDraft()
        d.apply(e)
        assertEquals("chunk ", d.text)
    }
}
