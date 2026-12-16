package dev.solus.core

/**
 * Whether the screen can be read right now, and what to say when it cannot.
 *
 * An app that exposes no accessibility nodes cannot be driven by a tree, so
 * the only way to see it is a captured frame. Android hands out no frames
 * without his tap: a capture session asks for consent every time, and it dies
 * when the app stops, when the screen locks, or when he revokes it. The app
 * therefore has to know which of those it is in at any moment, and say so in
 * words, rather than failing quietly or claiming a frame it never got.
 *
 * The rule this encodes: a refusal names the reason and the one thing that
 * fixes it, which is his tap. It never suggests the phone is broken, and it
 * never suggests that asking again is enough on its own.
 */
object ProjectionPlan {

    /** Never asked. */
    const val NONE = "none"

    /** The prompt is up on the phone and has no answer yet. */
    const val ASKED = "asked"

    /** A live session: frames may be read. */
    const val GRANTED = "granted"

    /** He said no. */
    const val REFUSED = "refused"

    /** A session that was live and is not any more. */
    const val ENDED = "ended"

    /** Frames may be read only from a live session that has a surface to draw on. */
    fun mayCapture(state: String, hasSurface: Boolean): Boolean =
        state == GRANTED && hasSurface

    /**
     * Whether only his tap can change this state.
     *
     * The states split in two, and the split is the point. Some need him:
     * nothing was asked yet, the prompt is waiting on an answer, he said no,
     * or the session ended. Others resolve by themselves: the session is open
     * and the display has not drawn anything yet. A line for the second kind
     * that asks him to do something is a lie about who has to act.
     */
    fun needsHim(state: String, hasSurface: Boolean): Boolean =
        !mayCapture(state, hasSurface) && !waiting(state, hasSurface)

    /** Open, and nothing drawn on it yet: this one resolves on its own. */
    fun waiting(state: String, hasSurface: Boolean): Boolean =
        state == GRANTED && !hasSurface

    /**
     * The line a frame request gets when only he can unblock it. Empty when
     * the request can be served, and empty for a state that resolves itself.
     */
    fun refusal(state: String, hasSurface: Boolean): String = when {
        !needsHim(state, hasSurface) -> ""
        state == REFUSED ->
            "he said no to screen capture on the phone, so the screen stays " +
                "unreadable until he taps Allow in Solus."
        state == ASKED ->
            "the screen-capture prompt is waiting on his phone; nothing is " +
                "captured until he taps Allow."
        state == ENDED ->
            "the screen-capture session ended (Android ends it when the app " +
                "stops or the screen locks); it needs his tap again in Solus."
        else ->
            "the screen cannot be read yet: he has to tap Allow on the " +
                "screen-capture prompt in Solus, and Android asks him for " +
                "every session. Nothing is captured until he does."
    }

    /**
     * What to say when a frame cannot be had right now, whichever kind of
     * state it is: his tap, or a wait that needs nothing from him.
     */
    fun blocked(state: String, hasSurface: Boolean): String =
        if (waiting(state, hasSurface))
            "the session is open and nothing has been drawn on it yet, which " +
                "resolves on its own: there is nothing for him to do. Ask " +
                "again in a moment."
        else refusal(state, hasSurface)

    /**
     * Whether a callback or a frame belongs to the session that is live now.
     *
     * A stopped session still delivers its last frame, and a frame from a dead
     * session must never be handed to the agent as if it were the screen.
     */
    fun current(sessionId: Int, arriving: Int): Boolean =
        sessionId > 0 && sessionId == arriving

    /**
     * What the agent is told about a frame it got. A frame is read once and
     * dropped: no file, no log line, no stored message.
     */
    fun frameNote(width: Int, height: Int): String =
        "one frame, ${width}x${height}, read once and dropped"

    /**
     * Why a tap on the captured display cannot be delivered, or "" when it can.
     *
     * Injecting input into a display other than the one the accessibility
     * service drives needs `android.permission.INJECT_EVENTS`, which is
     * signature-level: an ordinary installed app cannot hold it. The app says
     * so instead of tapping the main screen and calling it done.
     */
    fun tapRefusal(hasSession: Boolean, canInject: Boolean): String = when {
        !hasSession ->
            "there is no capture session, so there is no display to tap."
        !canInject ->
            "tapping the captured display needs a permission this app cannot " +
                "hold (INJECT_EVENTS); taps on the phone's own screen still " +
                "go through the normal tap path."
        else ->
            "this build cannot inject into a captured display: the calls it " +
                "needs are not in the public SDK. Taps on the phone's own " +
                "screen still go through the normal tap path."
    }
}
