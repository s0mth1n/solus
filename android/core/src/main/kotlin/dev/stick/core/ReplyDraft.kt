package dev.stick.core

/**
 * The reply the agent is still writing, folded from the event stream (12-19).
 *
 * Between turn_start and turn_end the agent streams "delta" events {"text"},
 * one per provider chunk (docs/APP_INTERFACE.md, Streaming drafts). The app
 * dropped them, so the owner watched a "working..." pulse for the whole
 * answer and then saw it land in one piece, while the web view and Telegram
 * showed it being written. The rules, as the interface doc states them:
 *
 * - delta: append to the draft.
 * - reply: the authoritative text; it replaces the draft (the caller adds
 *   the reply bubble, the draft just goes).
 * - stop: POST /v1/stop cut the turn mid-draft; no more deltas follow, and
 *   the partial text is kept in history, so it becomes a real bubble here.
 * - turn_start / turn_end: drafts are never final. A turn that ended without
 *   a reply (an error, a hand-off to a task) leaves no ghost bubble behind,
 *   and a new turn never continues a draft whose end was lost.
 *
 * Other events (tool_call, progress, a proactive reminder that lands mid-turn)
 * leave the draft alone: deltas pause while tools run and resume after.
 */
class ReplyDraft {
    var text: String = ""
        private set

    /** Folds one event in. Returns text the chat should keep as a finished bubble, or null. */
    fun apply(e: AgentEvent): String? {
        when (e.type) {
            "delta" -> e.text?.let { text += it }
            "reply", "turn_start", "turn_end" -> text = ""
            "stop" -> {
                val kept = text.takeIf { it.isNotBlank() }
                text = ""
                return kept
            }
        }
        return null
    }

    fun clear() { text = "" }
}
