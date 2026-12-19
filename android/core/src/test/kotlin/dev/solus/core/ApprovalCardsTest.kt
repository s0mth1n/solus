package dev.solus.core

import kotlin.test.Test
import kotlin.test.assertEquals

class ApprovalCardsTest {
    private fun ev(line: String): AgentEvent {
        val r = SseReader()
        r.feed("data: $line")
        return r.feed("") ?: error("did not parse: $line")
    }

    private fun fold(vararg lines: String): List<Approval> =
        lines.fold(emptyList()) { cards, l -> ApprovalCards.apply(cards, ev(l)) }

    @Test fun approvalOpensACard() {
        val cards = fold("""{"seq":1,"type":"approval","text":"Run rm -r x?","approval":{"id":"ap-3","summary":"rm -r x","risk":"high"}}""")
        assertEquals(listOf("ap-3"), cards.map { it.id })
        assertEquals("rm -r x", cards[0].summary)
    }

    @Test fun resolvedElsewhereClosesTheCard() {
        // The shape agent.py _resolved() emits: only id and status, answered on Telegram or by a link.
        val cards = fold(
            """{"seq":1,"type":"approval","approval":{"id":"ap-3","summary":"rm -r x","risk":"high"}}""",
            """{"seq":2,"type":"approval","approval":{"id":"ap-4","summary":"git push -f","risk":"high"}}""",
            """{"seq":3,"type":"approval_resolved","approval":{"id":"ap-3","status":"approved","choice":"once"}}""",
        )
        assertEquals(listOf("ap-4"), cards.map { it.id })
    }

    @Test fun timedOutAndCancelledCardsClose() {
        for (status in listOf("timeout", "cancelled", "denied")) {
            val cards = fold(
                """{"seq":1,"type":"approval","approval":{"id":"ap-9","summary":"s","risk":"high"}}""",
                """{"seq":2,"type":"approval_resolved","approval":{"id":"ap-9","status":"$status"}}""",
            )
            assertEquals(emptyList(), cards, status)
        }
    }

    @Test fun replayFromZeroLeavesOnlyOpenCards() {
        // After an app restart the stream replays the outbox from seq 0: a card and its close both come back.
        val cards = fold(
            """{"seq":10,"type":"approval","approval":{"id":"ap-1","summary":"a","risk":"high"}}""",
            """{"seq":11,"type":"approval_resolved","approval":{"id":"ap-1","status":"timeout"}}""",
            """{"seq":12,"type":"approval","approval":{"id":"ap-2","summary":"b","risk":"high"}}""",
        )
        assertEquals(listOf("ap-2"), cards.map { it.id })
    }

    @Test fun duplicateCardIsNotShownTwice() {
        val line = """{"seq":1,"type":"approval","approval":{"id":"ap-5","summary":"s","risk":"high"}}"""
        assertEquals(1, fold(line, line.replace("\"seq\":1", "\"seq\":2")).size)
    }

    @Test fun idLessApprovalAndOtherEventsChangeNothing() {
        // mirror.py's buttons-only "approval" has no card object: the real card arrives separately.
        val cards = fold(
            """{"seq":1,"type":"approval","approval":{"id":"ap-5","summary":"s","risk":"high"}}""",
            """{"seq":2,"type":"approval","text":"Allow?","buttons":["Yes","No"]}""",
            """{"seq":3,"type":"reply","text":"ok"}""",
            """{"seq":4,"type":"approval_resolved","approval":{"id":"","status":"approved"}}""",
        )
        assertEquals(listOf("ap-5"), cards.map { it.id })
    }
}
