package dev.solus.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull

class TolerantJsonTest {
    private fun parse(line: String): AgentEvent? {
        val r = SseReader()
        r.feed("data: $line")
        return r.feed("")
    }

    @Test fun anApprovalWithANullSummaryStillShowsItsCard() {
        // Python's None in a slot with a default: the strict decode threw and the card never appeared.
        val e = parse("""{"seq":4,"type":"approval","approval":{"id":"ap-1","summary":null,"risk":"high"}}""")
        assertNotNull(e)
        assertEquals("ap-1", e.approval?.id)
        assertEquals("", e.approval?.summary)
        assertEquals("high", e.approval?.risk)
    }

    @Test fun aWrongShapedFieldCostsThatFieldNotTheReply() {
        // "file" as a bare string used to drop the whole event, text and all.
        val e = parse("""{"seq":5,"type":"reply","text":"done","file":"report.pdf"}""")
        assertNotNull(e)
        assertEquals("done", e.text)
        assertNull(e.file)
    }

    @Test fun aWrongShapedNestedFieldKeepsTheRestOfTheObject() {
        val e = parse("""{"seq":6,"type":"approval","approval":{"id":"ap-2","summary":{"text":"rm -r x"},"risk":"high"}}""")
        assertEquals("ap-2", e?.approval?.id)
        assertEquals("high", e?.approval?.risk)
        assertEquals("", e?.approval?.summary)
    }

    @Test fun numbersAndQuotedValuesAreReadForWhatTheyAre() {
        val e = parse("""{"seq":"7","type":"approval","approval":{"id":42,"summary":"s","risk":"high"},"ok":"true"}""")
        assertNotNull(e)
        assertEquals(7L, e.seq)
        assertEquals("42", e.approval?.id)
        assertEquals(true, e.ok)
    }

    @Test fun nullOnANullableFieldIsJustNull() {
        val e = parse("""{"seq":8,"type":"tool_call","name":"shell","ok":null}""")
        assertEquals("shell", e?.name)
        assertNull(e?.ok)
    }

    @Test fun anApprovalWithNoIdIsDroppedButTheEventStays() {
        // A card cannot be answered without its id; the event itself is still delivered.
        val e = parse("""{"seq":9,"type":"approval","text":"Allow?","approval":{"summary":"s"}}""")
        assertNotNull(e)
        assertNull(e.approval)
        assertEquals("Allow?", e.text)
    }

    @Test fun anEventWithoutSeqOrTypeIsStillDropped() {
        assertNull(parse("""{"type":"reply","text":"no seq"}"""))
        assertNull(parse("""{"seq":10,"type":null,"text":"no type"}"""))
        assertNull(parse("""{"seq":{"n":1},"type":"reply"}"""))
        assertNull(parse("""[1,2]"""))
    }
}
