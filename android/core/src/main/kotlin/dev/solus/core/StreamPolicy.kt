package dev.solus.core

/**
 * How long the app trusts a quiet event stream, and how fast it comes back (12-19).
 *
 * The stream client had a read timeout of 0, which means "wait forever". The
 * agent writes ": keepalive" every 15 s when it has nothing to say
 * (appapi.KEEPALIVE), so a stream that stays silent much longer than that is
 * dead: the agent froze, or the phone changed networks and the socket went
 * half-open with no RST. With no timeout the app sat on that socket for good,
 * showing "connected" while every reply piled up unseen in the outbox. Three
 * missed keepalives is the cut; the reconnect then replays from the last seq,
 * so nothing is lost.
 */
object StreamPolicy {
    /** The agent's keepalive interval (backend/solus/appapi.py KEEPALIVE). */
    const val KEEPALIVE_SECONDS = 15L

    /** Silence after which the stream counts as dead: three missed keepalives. */
    const val READ_TIMEOUT_SECONDS = KEEPALIVE_SECONDS * 3
}

/**
 * Reconnect delays: 1 s, doubling to a 15 s cap, back to 1 s once the stream
 * delivers again. Session kept this inline; it is here so the numbers are
 * tested, and so a dead stream (now cut by the read timeout) retries quickly
 * instead of hammering a down agent or waiting minutes.
 */
class Backoff(private val first: Long = 1_000L, private val cap: Long = 15_000L) {
    private var wait = first

    /** The delay to sleep before the next attempt; each call doubles the following one up to the cap. */
    fun next(): Long {
        val w = wait
        wait = minOf(wait * 2, cap)
        return w
    }

    /** The stream opened or delivered: the next failure starts over at [first]. */
    fun reset() { wait = first }
}
