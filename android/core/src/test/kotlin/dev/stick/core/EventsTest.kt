package dev.stick.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull

class EventsTest {
    @Test fun parsesReplyEvent() {
        val r = SseReader()
        assertNull(r.feed(": keepalive"))
        assertNull(r.feed("""data: {"seq":5,"type":"reply","text":"hi","extra":1}"""))
        val e = r.feed("")
        assertNotNull(e)
        assertEquals(5L, e.seq)
        assertEquals("reply", e.type)
        assertEquals("hi", e.text)
    }

    @Test fun parsesApproval() {
        val r = SseReader()
        r.feed("""data: {"seq":9,"type":"approval","approval":{"id":"a1","summary":"Send message","risk":"external"}}""")
        val e = r.feed("")
        assertEquals("a1", e?.approval?.id)
        assertEquals("external", e?.approval?.risk)
    }

    @Test fun badJsonIsDroppedAndStreamContinues() {
        val r = SseReader()
        r.feed("data: {oops")
        assertNull(r.feed(""))
        r.feed("""data: {"seq":1,"type":"progress"}""")
        assertEquals(1L, r.feed("")?.seq)
    }

    @Test fun blankLineWithoutDataIsNothing() {
        assertNull(SseReader().feed(""))
    }

    @Test fun parsesToolCallWithNameAndOk() {
        val r = SseReader()
        r.feed("""data: {"seq":7,"type":"tool_call","name":"browser_open","ok":true}""")
        val e = r.feed("")
        assertNotNull(e)
        assertEquals("tool_call", e.type)
        assertEquals("browser_open", e.name)
        assertEquals(true, e.ok)
    }

    @Test fun parsesTurnMarkersAndControlTypes() {
        for (type in listOf("turn_start", "turn_end", "stop", "paused")) {
            val r = SseReader()
            r.feed("""data: {"seq":1,"type":"$type"}""")
            val e = r.feed("")
            assertEquals(type, e?.type)
            assertNull(e?.name)
        }
    }

    @Test fun sseIdLineIsIgnoredAndSeqComesFromTheJson() {
        // The stream sends `id: N` before each `data:`; reconnects use the JSON seq, not the SSE id.
        val r = SseReader()
        assertNull(r.feed("id: 42"))
        r.feed("""data: {"seq":42,"type":"reply","text":"yo"}""")
        val e = r.feed("")
        assertEquals(42L, e?.seq)
        assertEquals("yo", e?.text)
    }

    @Test fun failedToolCallKeepsOkFalse() {
        val r = SseReader()
        r.feed("""data: {"seq":8,"type":"tool_call","name":"phone_tap","ok":false}""")
        assertEquals(false, r.feed("")?.ok)
    }

    @Test fun multiLineDataIsJoinedWithNewlines() {
        // SSE allows one event split across data: lines; they join with a newline and parse as one JSON.
        val r = SseReader()
        r.feed("""data: {"seq":3,"type":"reply",""".trim())
        r.feed("""data: "text":"split"}""")
        val e = r.feed("")
        assertNotNull(e)
        assertEquals(3L, e.seq)
        assertEquals("split", e.text)
    }
}
