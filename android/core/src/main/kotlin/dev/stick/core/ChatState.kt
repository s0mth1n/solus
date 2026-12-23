package dev.stick.core

/**
 * What the chat screen shows about the connection and the composer, folded
 * from the event stream and the stream's own connect and drop signals
 * (milestone 5.3 and 5.4).
 *
 * Connection: ONLINE while events arrive; RECONNECTING after a drop while the
 * client retries; OFFLINE once a retry budget is spent; PAUSED when the agent
 * says new automatic work is paused (a "paused" event with paused=true), which
 * is a state of the agent, not of the link, so it outranks ONLINE only.
 *
 * Composer: the primary button is SEND when the box is reachable and nothing
 * is being answered, STOP while a turn runs (between turn_start and turn_end,
 * until a stop or reply ends it), and DISABLED while offline: a message typed
 * then is kept in the box, never sent into a dead link.
 *
 * The banner and the send-to-stop morph follow Hermes Mobile's
 * ChatConnectionBanner.kt and ChatComposer.kt (Hy4ri/hermes-mobile,
 * Apache-2.0); the rules here are ours, from docs/APP_INTERFACE.md.
 */
class ChatState(private val retryBudget: Int = 5) {
    enum class Connection { ONLINE, RECONNECTING, OFFLINE, PAUSED }
    enum class Action { SEND, STOP, DISABLED }

    var connection: Connection = Connection.RECONNECTING
        private set
    private var linkUp = false
    private var paused = false
    private var failedRetries = 0
    private var turnRunning = false

    val action: Action
        get() = when {
            !linkUp -> Action.DISABLED
            turnRunning -> Action.STOP
            else -> Action.SEND
        }

    /** The stream opened (or reopened). */
    fun connected() {
        linkUp = true
        failedRetries = 0
        refresh()
    }

    /** The stream dropped; the client is about to retry. */
    fun dropped() {
        linkUp = false
        refresh()
    }

    /** One retry failed. Past the budget the banner says offline. */
    fun retryFailed() {
        linkUp = false
        failedRetries++
        refresh()
    }

    fun apply(e: AgentEvent) {
        when (e.type) {
            "paused" -> e.paused?.let { paused = it }
            "turn_start" -> turnRunning = true
            "turn_end", "stop" -> turnRunning = false
        }
        refresh()
    }

    private fun refresh() {
        connection = when {
            !linkUp && failedRetries >= retryBudget -> Connection.OFFLINE
            !linkUp -> Connection.RECONNECTING
            paused -> Connection.PAUSED
            else -> Connection.ONLINE
        }
    }

    /** The banner line, or null when nothing needs saying. */
    fun banner(): String? = when (connection) {
        Connection.ONLINE -> null
        Connection.RECONNECTING -> "Reconnecting…"
        Connection.OFFLINE -> "Can't reach Stick. Messages you write wait here until it's back."
        Connection.PAUSED -> "New automatic work is paused. Say resume to start it again."
    }
}
