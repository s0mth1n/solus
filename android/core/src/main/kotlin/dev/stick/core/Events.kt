package dev.stick.core

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class FileRef(val name: String = "", val mime: String = "", val url: String = "")

@Serializable
data class Approval(val id: String, val summary: String = "", val risk: String = "")

/**
 * One event from GET /v1/events (docs/APP_INTERFACE.md).
 * type: reply, react, file, approval, approval_resolved, progress, proactive, turn_start, turn_end, tool_call, stop, paused, delta.
 * tool_call carries name (the tool) and ok (whether it worked); turn_start/turn_end bracket one owner turn.
 */
@Serializable
data class AgentEvent(
    val seq: Long,
    val type: String,
    val text: String? = null,
    val emoji: String? = null,
    /** paused: whether new automatic work is now paused (POST /v1/pause, /v1/resume). */
    val paused: Boolean? = null,
    val file: FileRef? = null,
    val approval: Approval? = null,
    val name: String? = null,
    val ok: Boolean? = null,
    /** react: whose message it is on ("user" = the owner's), and that message's /v1/history id. */
    val target: String? = null,
    @SerialName("msg_id") val msgId: Long? = null,
    /** tool_call extras (docs/APP_INTERFACE.md): short redacted summaries. */
    val args: String? = null,
    val result: String? = null,
    @SerialName("call_id") val callId: String? = null,
    @SerialName("exit_code") val exitCode: Int? = null,
    val truncated: Boolean? = null,
    val title: String? = null,
)

/**
 * Where a "react" event lands in the chat list.
 *
 * A reaction is the agent's mark on the OWNER's message (12-19): mirror.py
 * sends {"type":"react","emoji","target":"user","msg_id": <history id of the
 * owner's bubble>}, and it comes first, before the reply. The app stamped it
 * on the agent's previous answer instead, so the 👀 for a new question showed
 * under the last reply, and in an empty chat it became an emoji-only agent
 * bubble. Owner bubbles carry the history id POST /v1/message returned.
 */
object Reactions {
    /** One chat bubble as far as placing a reaction goes. */
    data class Bubble(val owner: Boolean, val historyId: Long?)

    /** Index into [bubbles] the reaction belongs to, or -1 to drop it (never a new bubble). */
    fun target(bubbles: List<Bubble>, e: AgentEvent): Int {
        if (e.type != "react" || e.emoji.isNullOrEmpty()) return -1
        if (e.target != null && e.target != "user") return -1
        val id = e.msgId
        if (id != null) {
            val exact = bubbles.indexOfLast { it.owner && it.historyId == id }
            if (exact >= 0) return exact
            // The stream can beat the POST's answer: the newest owner bubble still waiting
            // for its id is the one this reaction is on.
            val last = bubbles.indexOfLast { it.owner }
            return if (last >= 0 && bubbles[last].historyId == null) last else -1
        }
        // target "user" with no id: the message was written on Telegram and has no bubble here.
        if (e.target == "user") return -1
        // An older agent sends neither field; its reactions were on the owner's message too.
        return bubbles.indexOfLast { it.owner }
    }
}

/** Feeds an SSE stream line by line; returns an event when a blank line ends one. Comments and other fields are ignored. */
class SseReader {
    private val data = StringBuilder()

    fun feed(line: String): AgentEvent? {
        if (line.isEmpty()) {
            if (data.isEmpty()) return null
            val text = data.toString()
            data.clear()
            // One bad field costs that field, not the whole event (12-19): see TolerantJson.
            return TolerantJson.decode(AgentEvent.serializer(), text)
        }
        if (line.startsWith("data:")) {
            if (data.isNotEmpty()) data.append('\n')
            data.append(line.removePrefix("data:").removePrefix(" "))
        }
        return null
    }
}

/**
 * The open approval cards, folded from the event stream.
 *
 * An answered card has to leave the app even when the app did not answer it
 * (12-19). The agent closes a card with an "approval_resolved" event carrying
 * the card's id and a status (approved, denied, timeout, cancelled) whether the
 * answer came from Telegram, a one-time link, the app, a timeout or a stopped
 * task. The app ignored that event, so a card answered anywhere else, or one
 * that timed out, stayed on screen with live Approve/Deny buttons that could
 * only fail with "already answered". The same thing happened after every app
 * restart: the stream replays from seq 0, every old "approval" in the outbox
 * came back as an open card, and its closing event was dropped.
 */
object ApprovalCards {
    fun apply(cards: List<Approval>, e: AgentEvent): List<Approval> {
        val a = e.approval ?: return cards
        if (a.id.isEmpty()) return cards
        return when (e.type) {
            "approval" -> if (cards.any { it.id == a.id }) cards else cards + a
            "approval_resolved" -> cards.filterNot { it.id == a.id }
            else -> cards
        }
    }
}
