package dev.solus.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class StreamPolicyTest {
    @Test fun aQuietStreamIsCutAfterMissedKeepalivesNotNever() {
        // 0 meant "wait forever" on a half-open socket; one late keepalive must not cut a live stream.
        assertTrue(StreamPolicy.READ_TIMEOUT_SECONDS > 0)
        assertTrue(StreamPolicy.READ_TIMEOUT_SECONDS >= 2 * StreamPolicy.KEEPALIVE_SECONDS)
        assertTrue(StreamPolicy.READ_TIMEOUT_SECONDS <= 60)
    }

    @Test fun backoffDoublesToTheCap() {
        val b = Backoff()
        assertEquals(listOf(1_000L, 2_000L, 4_000L, 8_000L, 15_000L, 15_000L), List(6) { b.next() })
    }

    @Test fun aDeliveringStreamStartsTheBackoffOver() {
        val b = Backoff()
        repeat(4) { b.next() }
        b.reset()
        assertEquals(1_000L, b.next())
        assertEquals(2_000L, b.next())
    }
}
