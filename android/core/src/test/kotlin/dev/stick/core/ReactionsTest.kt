package dev.stick.core

import kotlin.test.Test
import kotlin.test.assertEquals

class ReactionsTest {
    private fun ev(line: String): AgentEvent {
        val r = SseReader()
        r.feed("data: $line")
        return r.feed("") ?: error("did not parse: $line")
    }

    private val you = { id: Long? -> Reactions.Bubble(owner = true, historyId = id) }
    private val stick = Reactions.Bubble(owner = false, historyId = null)

    @Test fun reactLandsOnTheOwnersMessageNotTheLastReply() {
        // The shape mirror.py emits, before the reply to the owner's newest message (history id 41).
        val chat = listOf(you(40), stick, you(41))
        val e = ev("""{"seq":5,"type":"react","emoji":"👀","target":"user","msg_id":41}""")
        assertEquals("👀", e.emoji)
        assertEquals(41L, e.msgId)
        assertEquals(2, Reactions.target(chat, e))
    }

    @Test fun reactOnAnOlderOwnerMessageFindsItById() {
        val chat = listOf(you(40), stick, you(41), stick)
        assertEquals(0, Reactions.target(chat, ev("""{"seq":6,"type":"react","emoji":"👍","target":"user","msg_id":40}""")))
    }

    @Test fun emptyChatNeverGetsAnEmojiOnlyBubble() {
        assertEquals(-1, Reactions.target(emptyList(), ev("""{"seq":1,"type":"react","emoji":"👀","target":"user","msg_id":3}""")))
        assertEquals(-1, Reactions.target(listOf(stick), ev("""{"seq":1,"type":"react","emoji":"👀","target":"user","msg_id":3}""")))
    }

    @Test fun reactBeforeThePostAnsweredGoesToThePendingBubble() {
        // The stream can deliver the reaction before POST /v1/message returns the bubble's id.
        val chat = listOf(you(40), stick, you(null))
        assertEquals(2, Reactions.target(chat, ev("""{"seq":7,"type":"react","emoji":"👀","target":"user","msg_id":42}""")))
    }

    @Test fun reactForAMessageThatIsNotHereIsDropped() {
        // Written on Telegram: history_id_of has no app id for it, or an id no bubble here carries.
        val chat = listOf(you(40), stick)
        assertEquals(-1, Reactions.target(chat, ev("""{"seq":8,"type":"react","emoji":"👀","target":"user"}""")))
        assertEquals(-1, Reactions.target(chat, ev("""{"seq":9,"type":"react","emoji":"👀","target":"user","msg_id":77}""")))
    }

    @Test fun legacyReactWithoutTargetGoesToTheLastOwnerMessage() {
        val chat = listOf(you(null), stick)
        assertEquals(0, Reactions.target(chat, ev("""{"seq":2,"type":"react","emoji":"👀"}""")))
    }

    @Test fun nonReactOrEmptyEmojiPlacesNothing() {
        val chat = listOf(you(1))
        assertEquals(-1, Reactions.target(chat, ev("""{"seq":3,"type":"reply","text":"hi"}""")))
        assertEquals(-1, Reactions.target(chat, ev("""{"seq":4,"type":"react","emoji":"","target":"user","msg_id":1}""")))
    }
}
