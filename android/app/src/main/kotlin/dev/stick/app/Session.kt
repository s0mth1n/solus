package dev.stick.app

import android.content.Context
import android.util.Log
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import dev.stick.core.AgentEvent
import dev.stick.core.Approval
import dev.stick.core.ApprovalCards
import dev.stick.core.Backoff
import dev.stick.core.ChatState
import dev.stick.core.Reactions
import dev.stick.core.ReplyDraft
import dev.stick.core.SettingsList
import dev.stick.core.ToolSteps
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import okhttp3.Call

/** [historyId] is the owner bubble's /v1/history id, so a react event can find the message it is on. */
data class ChatItem(val id: Long, val who: String, val text: String, val react: String? = null, val historyId: Long? = null, val at: Long = System.currentTimeMillis())

/** The app's live link to the agent: follows the event stream, keeps the chat list and pending approvals. */
object Session {
    val items = mutableStateListOf<ChatItem>()
    val approvals = mutableStateListOf<Approval>()
    var status by mutableStateOf("not connected")
        private set

    /** True from send until the agent's next message lands; drives the working bubble. */
    var working by mutableStateOf(false)
        private set

    /** The reply the agent is writing right now, from "delta" events; empty when there is none (12-19). */
    var draft by mutableStateOf("")
        private set

    /** New automatic work is paused (the "paused" event, POST /v1/pause); the owner's chat still runs (12-19). */
    var paused by mutableStateOf(false)
        private set

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var job: Job? = null
    private var call: Call? = null
    private var lastSeq = 0L
    private var nextId = 0L
    private var api: AgentApi? = null
    private val replyDraft = ReplyDraft()

    // The banner and the composer's send/stop come from ChatState, the turn's tools from ToolSteps;
    // the rules live in core with their tests (plan 5.2 to 5.4). These mirror them for Compose.
    private val chat = ChatState()
    private val toolSteps = ToolSteps()
    val steps = mutableStateListOf<ToolSteps.Step>()
    var connection by mutableStateOf(chat.connection)
        private set
    var action by mutableStateOf(chat.action)
        private set
    var banner by mutableStateOf(chat.banner())
        private set

    /** Settings as limits and preferences (plan 5.7), read from GET /v1/settings. */
    var settings by mutableStateOf<SettingsList.Groups?>(null)
        private set
    var settingsNote by mutableStateOf("")
        private set

    private fun syncChat() {
        connection = chat.connection
        action = chat.action
        banner = chat.banner()
    }

    private const val TAG = "Session"

    @Synchronized fun start(ctx: Context) {
        if (job?.isActive == true) return
        val app = ctx.applicationContext
        job = scope.launch {
            val backoff = Backoff()
            while (isActive) {
                // Re-read the token on every attempt: the in-process agent creates its own on first start.
                val token = Prefs.agentToken(app).ifEmpty { PythonHost.appToken(app) }
                if (token.isEmpty()) {
                    api = null
                    status = "waiting for the agent (${PythonHost.status})"
                    delay(2000)
                    continue
                }
                val a = AgentApi(Prefs.agentUrl(app), token)
                api = a
                try {
                    status = "connecting"
                    a.events(lastSeq, { call = it }, onOpen = { status = "connected"; backoff.reset(); chat.connected(); syncChat() }) { e -> backoff.reset(); handle(e) }
                    status = "disconnected, retrying"
                    chat.dropped(); syncChat()
                } catch (e: Exception) {
                    if (!isActive) break
                    status = "offline: ${e.message ?: e.javaClass.simpleName}"
                    chat.retryFailed(); syncChat()
                }
                // A dead stream now ends in a read timeout (StreamPolicy) and lands here like any drop (12-19).
                delay(backoff.next())
            }
        }
    }

    @Synchronized fun stop() {
        job?.cancel()
        call?.cancel()
        job = null
        api = null
    }

    fun restart(ctx: Context) { stop(); start(ctx) }

    private fun add(who: String, text: String): Long {
        val id = nextId++
        items.add(ChatItem(id, who, text))
        Log.i(TAG, "chat appended: who=$who len=${text.length} count=${items.size}")
        return id
    }

    private fun handle(e: AgentEvent) {
        if (e.seq in 1..lastSeq) return
        lastSeq = maxOf(lastSeq, e.seq)
        Log.i(TAG, "event: type=${e.type} seq=${e.seq}")
        when (e.type) {
            "reply", "proactive" -> if (!e.text.isNullOrEmpty()) { working = false; add("Stick", e.text!!) }
            "file" -> { working = false; add("Stick", "File: ${e.file?.name ?: ""}") }
            "react" -> e.emoji?.let { em ->
                // A react is on the OWNER's message (target "user", msg_id = its history id), and it
                // comes before the reply: it used to land on the previous answer, or become an
                // emoji-only bubble in an empty chat (12-19). Placement is tested in core.
                val idx = Reactions.target(items.map { Reactions.Bubble(it.who == "You", it.historyId) }, e)
                if (idx >= 0) {
                    items[idx] = items[idx].copy(react = em, historyId = items[idx].historyId ?: e.msgId)
                    Log.i(TAG, "react $em on item ${items[idx].id}")
                }
            }
            // A card answered on Telegram, by a link, by timeout or by a stopped task closes with
            // approval_resolved; without it the card stayed with live buttons, and every old card
            // came back after a restart's replay (12-19). The folding rule lives in core, tested.
            "approval", "approval_resolved" -> {
                val next = ApprovalCards.apply(approvals, e)
                if (next != approvals.toList()) { approvals.clear(); approvals.addAll(next) }
            }
            // A turn can end without a reply (error, stop); never leave the working bubble on.
            "turn_end", "stop" -> working = false
            "paused" -> e.paused?.let { paused = it }
            else -> Unit
        }
        // Deltas build the live draft bubble; the reply replaces it, a stop keeps it as a finished
        // bubble, turn markers clear it. The rules are ReplyDraft's, tested in core (12-19). This runs
        // after the reply bubble is added, so no frame shows the answer missing.
        replyDraft.apply(e)?.let { add("Stick", it) }
        draft = replyDraft.text
        chat.apply(e)
        syncChat()
        if (toolSteps.apply(e)) { steps.clear(); steps.addAll(toolSteps.all) }
    }

    /** Reads the settings list once more; the screen shows [settings] or [settingsNote]. */
    fun loadSettings() {
        val a = api
        if (a == null) { settingsNote = "Not connected yet."; return }
        scope.launch {
            try {
                val g = SettingsList.parse(a.settings())
                settings = g
                settingsNote = if (g == null) "The settings list could not be read." else ""
            } catch (e: Exception) {
                settingsNote = "The settings list could not be read: ${e.message ?: e.javaClass.simpleName}"
            }
        }
    }

    /** Asks the agent to stop the current turn. */
    fun stopTurn() {
        val a = api ?: return
        working = false
        scope.launch { try { a.stop() } catch (e: Exception) { add("Stick", "(stop failed) ${e.message}") } }
    }

    /** Clears the conversation on the agent and in the app. */
    fun clearChat() {
        val a = api
        items.clear()
        approvals.clear()
        replyDraft.clear()
        draft = ""
        lastSeq = 0L
        if (a != null) scope.launch { try { a.clear() } catch (e: Exception) { add("Stick", "(clear failed) ${e.message}") } }
    }

    fun send(text: String) {
        val a = api
        working = true
        val mine = add("You", text)
        if (a == null) { working = false; add("Stick", "(not connected yet: the agent is starting or needs keys in Settings)"); return }
        scope.launch {
            try {
                val hid = a.send(text)
                if (hid != null) {
                    val i = items.indexOfFirst { it.id == mine }
                    if (i >= 0 && items[i].historyId == null) items[i] = items[i].copy(historyId = hid)
                }
                Log.i(TAG, "send ok: len=${text.length}")
                val before = lastSeq
                delay(90_000)
                if (lastSeq == before) { working = false; add("Stick", "(no reply after 90s. Agent: ${PythonHost.status})") }
            } catch (e: Exception) { working = false; add("Stick", "(send failed) ${e.message}") }
        }
    }

    fun decide(approval: Approval, yes: Boolean) {
        val a = api ?: return
        scope.launch {
            try {
                a.approve(approval.id, yes)
                approvals.removeAll { it.id == approval.id }
            } catch (e: AgentApi.HttpError) {
                // Already answered elsewhere (409) or expired (404): the card is dead, so drop it
                // rather than leave buttons that can only fail again (12-19).
                if (e.code == 404 || e.code == 409) {
                    approvals.removeAll { it.id == approval.id }
                    add("Stick", "(that approval was already answered or has expired)")
                } else add("Stick", "(approval failed) ${e.message}")
            } catch (e: Exception) { add("Stick", "(approval failed) ${e.message}") }
        }
    }
}
