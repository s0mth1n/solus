package dev.stick.core

/**
 * Whether the app is on the device-idle whitelist (exempt from battery
 * optimisation), and what the app says about it.
 *
 * The embedded agent serves HTTP on 127.0.0.1:8787. In deep Doze, or after a
 * natural screen-off, that socket stops answering unless the app is on the
 * device-idle whitelist: the foreground service and the wake lock are not
 * enough (B18; a retest with the whitelist passed 6 of 6). Older builds said
 * battery_exempt:true while the app was not whitelisted (B19), which sent the
 * debugging the wrong way for days. So the one rule this encodes (12-19): only
 * the OS saying yes, read just now, reads as exempt. A read that failed, or was
 * never made, is unknown, and unknown is reported as unknown - never as
 * exempt, and never folded into "not exempt" either, because "the app could
 * not ask" and "the OS said no" need different fixes.
 */
object DozeExemption {

    enum class State { EXEMPT, NOT_EXEMPT, UNKNOWN }

    /**
     * The state from the OS's answer. Pass the result of
     * PowerManager.isIgnoringBatteryOptimizations, or null when it could not
     * be read (no PowerManager, a thrown exception). Read it fresh every time
     * the state is shown or reported: the owner can revoke the exemption in
     * Android settings at any moment, and a cached true is exactly B19.
     */
    fun of(osSays: Boolean?): State = when (osSays) {
        true -> State.EXEMPT
        false -> State.NOT_EXEMPT
        null -> State.UNKNOWN
    }

    /**
     * The value for a device report (the phone ping): true only when the OS
     * said so, false only when it said no, absent (null) when unknown. A
     * reader that sees no key must not assume either way.
     */
    fun reportValue(s: State): Boolean? = when (s) {
        State.EXEMPT -> true
        State.NOT_EXEMPT -> false
        State.UNKNOWN -> null
    }

    /** Short value for the settings row. */
    fun label(s: State): String = when (s) {
        State.EXEMPT -> "Exempt"
        State.NOT_EXEMPT -> "Not exempt"
        State.UNKNOWN -> "Unknown"
    }

    /** One line under the row: what this means for the agent while the screen is off. */
    fun detail(s: State): String = when (s) {
        State.EXEMPT ->
            "Android lets the agent keep answering while the screen is off."
        State.NOT_EXEMPT ->
            "In Doze or after the screen goes off the agent can stop answering. Tap Allow to exempt Stick."
        State.UNKNOWN ->
            "Could not read the battery optimisation setting. Treat the agent as not exempt."
    }

    /** Whether to offer the button that asks Android for the exemption. Only on tap, never on its own. */
    fun offerRequest(s: State): Boolean = s != State.EXEMPT
}
