package dev.stick.app

import dev.stick.core.AgentEvent
import dev.stick.core.SseReader
import dev.stick.core.StreamPolicy
import java.util.concurrent.TimeUnit
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import okhttp3.Call
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

/** Client for the agent's HTTP interface (docs/APP_INTERFACE.md). All calls are blocking: run them off the main thread. */
class AgentApi(private val base: String, private val token: String) {
    private val http = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .callTimeout(30, TimeUnit.SECONDS)
        .build()
    // No call timeout (the stream is meant to stay open), but a read timeout: the agent sends a
    // keepalive every 15 s, so a stream silent for three of them is dead, and Session reconnects
    // from the last seq. With 0 a frozen agent or a half-open socket hung the app forever (12-19).
    private val stream = http.newBuilder().callTimeout(0, TimeUnit.SECONDS)
        .readTimeout(StreamPolicy.READ_TIMEOUT_SECONDS, TimeUnit.SECONDS).build()
    private val json = "application/json".toMediaType()

    private fun req(path: String) = Request.Builder()
        .url(base.trimEnd('/') + path)
        .header("Authorization", "Bearer $token")

    /** Returns the owner bubble's /v1/history id (202 {"msg_id"}), which a later react event names; null if absent. */
    fun send(text: String): Long? {
        val body = buildJsonObject { put("text", text) }.toString().toRequestBody(json)
        return http.newCall(req("/v1/message").post(body).build()).execute().use {
            check(it.isSuccessful) { "agent returned HTTP ${it.code}" }
            try {
                Json.parseToJsonElement(it.body?.string().orEmpty()).jsonObject["msg_id"]?.jsonPrimitive?.longOrNull
            } catch (e: Exception) { null }
        }
    }

    /** A refused call, with its status, for callers that act on the code (12-19). */
    class HttpError(val code: Int) : IllegalStateException("agent returned HTTP $code")

    /** 409 means the card was already answered elsewhere, 404 that it expired or is gone. */
    fun approve(id: String, yes: Boolean) {
        val body = buildJsonObject { put("id", id); put("decision", if (yes) "yes" else "no") }.toString().toRequestBody(json)
        http.newCall(req("/v1/approval").post(body).build()).execute().use {
            if (!it.isSuccessful) throw HttpError(it.code)
        }
    }

    fun health(): String =
        http.newCall(req("/v1/health").get().build()).execute().use {
            check(it.isSuccessful) { "agent returned HTTP ${it.code}" }
            it.body?.string().orEmpty()
        }

    /** The settings list with each entry's kind, limit or preference (GET /v1/settings, read-only). */
    fun settings(): String =
        http.newCall(req("/v1/settings").get().build()).execute().use {
            check(it.isSuccessful) { "agent returned HTTP ${it.code}" }
            it.body?.string().orEmpty()
        }

    /** Asks the agent to stop the current turn (docs/APP_INTERFACE.md). */
    fun stop(): String = postEmpty("/v1/stop")

    /** Pauses the agent loop; the event stream reports "paused". */
    fun pause(): String = postEmpty("/v1/pause")

    /** Resumes a paused agent loop. */
    fun resume(): String = postEmpty("/v1/resume")

    /** Clears the conversation. The app clears its own chat list too. */
    fun clear(): String = postEmpty("/v1/clear")

    /** Runs one browser_* tool directly, for checking tools apart from the agent. */
    fun tool(name: String, args: kotlinx.serialization.json.JsonObject = kotlinx.serialization.json.buildJsonObject {}): String {
        val body = buildJsonObject { put("name", name); put("args", args) }.toString().toRequestBody(json)
        return http.newCall(req("/v1/tool").post(body).build()).execute().use {
            check(it.isSuccessful) { "agent returned HTTP ${it.code}" }
            it.body?.string().orEmpty()
        }
    }

    private fun postEmpty(path: String): String =
        http.newCall(req(path).post("".toRequestBody(json)).build()).execute().use {
            check(it.isSuccessful) { "agent returned HTTP ${it.code}" }
            it.body?.string().orEmpty()
        }

    /** Reads the event stream until it ends or [onCall]'s call is cancelled. Blocks. */
    fun events(since: Long, onCall: (Call) -> Unit, onOpen: () -> Unit = {}, onEvent: (AgentEvent) -> Unit) {
        val call = stream.newCall(req("/v1/events?since=$since").header("Accept", "text/event-stream").get().build())
        onCall(call)
        call.execute().use { r ->
            check(r.isSuccessful) { "agent returned HTTP ${r.code}" }
            onOpen()
            val src = r.body!!.source()
            val reader = SseReader()
            while (!src.exhausted()) {
                reader.feed(src.readUtf8LineStrict())?.let(onEvent)
            }
        }
    }
}
