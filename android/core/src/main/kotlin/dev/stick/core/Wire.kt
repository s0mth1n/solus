package dev.stick.core

import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject

/**
 * Line protocol of the phone-control socket (agent to app). One JSON object per line.
 * Request: {"token":"..","id":1,"method":"tap","params":{...}}
 * Reply:   {"id":1,"ok":true,"result":{...}} or {"id":1,"ok":false,"error":".."}
 */
object Wire {
    /** The reply line, and whether the connection must be closed after it. */
    class Outcome(val reply: String, val close: Boolean)

    fun same(a: String, b: String): Boolean =
        MessageDigest.isEqual(a.toByteArray(StandardCharsets.UTF_8), b.toByteArray(StandardCharsets.UTF_8))

    fun handle(line: String, token: String, call: (String, JsonObject) -> JsonObject): Outcome {
        val req: JsonObject = try {
            Json.parseToJsonElement(line).jsonObject
        } catch (e: Exception) {
            return Outcome(fail(JsonNull, "bad request"), false)
        }
        val id: JsonElement = req["id"] ?: JsonNull
        val given = text(req["token"]) ?: ""
        if (token.isEmpty() || !same(given, token)) return Outcome(fail(id, "bad token"), true)
        val method = text(req["method"])
            ?: return Outcome(fail(id, "missing method"), false)
        val params = (req["params"] as? JsonObject) ?: JsonObject(emptyMap())
        return try {
            val result = call(method, params)
            Outcome(buildJsonObject { put("id", id); put("ok", JsonPrimitive(true)); put("result", result) }.toString(), false)
        } catch (e: Exception) {
            Outcome(fail(id, e.message ?: e.javaClass.simpleName), false)
        }
    }

    /**
     * A field's text, or null when it is absent, null, an object or an array.
     * `.jsonPrimitive` throws on an object or array, and that throw left handle()
     * before any reply: the socket's catch then dropped the connection with no
     * line at all, against the one-reply-per-request contract (12-19).
     */
    private fun text(e: JsonElement?): String? = (e as? JsonPrimitive)?.contentOrNull

    private fun fail(id: JsonElement, msg: String): String =
        buildJsonObject { put("id", id); put("ok", JsonPrimitive(false)); put("error", JsonPrimitive(msg)) }.toString()
}
