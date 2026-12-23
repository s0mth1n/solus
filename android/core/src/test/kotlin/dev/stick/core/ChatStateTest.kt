package dev.stick.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull

class ChatStateTest {
    private var seq = 0L
    private fun ev(type: String, paused: Boolean? = null) = AgentEvent(seq = ++seq, type = type, paused = paused)

    @Test fun startsReconnectingAndGoesOnlineWhenTheStreamOpens() {
        val s = ChatState()
        assertEquals(ChatState.Connection.RECONNECTING, s.connection)
        assertEquals(ChatState.Action.DISABLED, s.action)
        s.connected()
        assertEquals(ChatState.Connection.ONLINE, s.connection)
        assertNull(s.banner())
        assertEquals(ChatState.Action.SEND, s.action)
    }

    @Test fun aRunningTurnMakesTheButtonStopUntilItEnds() {
        val s = ChatState().apply { connected() }
        s.apply(ev("turn_start"))
        assertEquals(ChatState.Action.STOP, s.action)
        s.apply(ev("turn_end"))
        assertEquals(ChatState.Action.SEND, s.action)
        s.apply(ev("turn_start"))
        s.apply(ev("stop"))
        assertEquals(ChatState.Action.SEND, s.action)
    }

    @Test fun aDropRetriesAndOnlyThenSaysOffline() {
        val s = ChatState(retryBudget = 2).apply { connected() }
        s.dropped()
        assertEquals(ChatState.Connection.RECONNECTING, s.connection)
        s.retryFailed()
        assertEquals(ChatState.Connection.RECONNECTING, s.connection)
        s.retryFailed()
        assertEquals(ChatState.Connection.OFFLINE, s.connection)
        assertEquals(ChatState.Action.DISABLED, s.action)
        s.connected()
        assertEquals(ChatState.Connection.ONLINE, s.connection)
    }

    @Test fun pausedIsTheAgentsStateAndALostLinkStillWins() {
        val s = ChatState().apply { connected() }
        s.apply(ev("paused", paused = true))
        assertEquals(ChatState.Connection.PAUSED, s.connection)
        assertEquals(ChatState.Action.SEND, s.action)   // he can still talk to it
        s.dropped()
        assertEquals(ChatState.Connection.RECONNECTING, s.connection)
        s.connected()
        assertEquals(ChatState.Connection.PAUSED, s.connection)
        s.apply(ev("paused", paused = false))
        assertEquals(ChatState.Connection.ONLINE, s.connection)
    }

    @Test fun theBannerNeverNamesACommand() {
        val s = ChatState(retryBudget = 0)
        s.retryFailed()
        listOf(s.banner(), ChatState().apply { connected(); apply(ev("paused", paused = true)) }.banner())
            .forEach { b -> assert(b != null && !b.contains("/")) { b.toString() } }
    }
}
