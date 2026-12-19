package dev.solus.core

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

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
    val file: FileRef? = null,
    val approval: Approval? = null,
    val name: String? = null,
    val ok: Boolean? = null,
)

/** Feeds an SSE stream line by line; returns an event when a blank line ends one. Comments and other fields are ignored. */
class SseReader {
    private val data = StringBuilder()
    private val json = Json { ignoreUnknownKeys = true }

    fun feed(line: String): AgentEvent? {
        if (line.isEmpty()) {
            if (data.isEmpty()) return null
            val text = data.toString()
            data.clear()
            return try { json.decodeFromString(AgentEvent.serializer(), text) } catch (e: Exception) { null }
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
