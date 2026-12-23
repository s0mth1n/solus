@file:OptIn(ExperimentalSerializationApi::class)

package dev.stick.core

import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.KSerializer
import kotlinx.serialization.descriptors.PrimitiveKind
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.descriptors.StructureKind
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.longOrNull

/**
 * Decodes the agent's JSON so that one bad field costs that field, not the event (12-19).
 *
 * SseReader decoded each event in one strict pass, so a single field of the
 * wrong shape threw and the whole event was dropped without a trace: an
 * approval with "summary": null never showed its card (the agent then waited
 * for an answer that could not come), and a reply whose "file" was a bare
 * string vanished, text and all. The agent is Python, where None and a number
 * in a string slot are easy to emit, and the app outlives the agent version
 * it was built against.
 *
 * Pass 1 is the normal decode, lenient about nulls (coerceInputValues: null
 * on a field with a default takes the default) and about unknown keys. If
 * that still fails, pass 2 walks the JSON against the class's own descriptor
 * and keeps only what fits: a number where a string goes becomes its text, a
 * value of the wrong kind is dropped so the field takes its default, a nested
 * object is cleaned the same way. What cannot be saved (a missing seq or
 * type, an approval with no id) still drops: the event, or that one nested
 * object, is unusable without it.
 */
object TolerantJson {
    val json = Json {
        ignoreUnknownKeys = true
        coerceInputValues = true
        explicitNulls = false
    }

    fun <T> decode(serializer: KSerializer<T>, text: String): T? {
        try {
            return json.decodeFromString(serializer, text)
        } catch (e: Exception) {
            // a field of the wrong shape: fall through to the salvage pass
        }
        val tree = try { json.parseToJsonElement(text) } catch (e: Exception) { return null }
        val clean = fit(serializer.descriptor, tree) ?: return null
        return try { json.decodeFromJsonElement(serializer, clean) } catch (e: Exception) { null }
    }

    /** [v] reshaped to what [d] accepts, or null when nothing of it can stand there. */
    private fun fit(d: SerialDescriptor, v: JsonElement): JsonElement? {
        if (v is JsonNull) return if (d.isNullable) JsonNull else null
        return when (d.kind) {
            PrimitiveKind.STRING, PrimitiveKind.CHAR -> (v as? JsonPrimitive)?.let { JsonPrimitive(it.content) }
            PrimitiveKind.BOOLEAN -> (v as? JsonPrimitive)?.booleanOrNull?.let { JsonPrimitive(it) }
            PrimitiveKind.LONG, PrimitiveKind.INT, PrimitiveKind.SHORT, PrimitiveKind.BYTE ->
                (v as? JsonPrimitive)?.let { p -> p.longOrNull ?: p.doubleOrNull?.takeIf { it % 1.0 == 0.0 }?.toLong() }
                    ?.let { JsonPrimitive(it) }
            PrimitiveKind.DOUBLE, PrimitiveKind.FLOAT -> (v as? JsonPrimitive)?.doubleOrNull?.let { JsonPrimitive(it) }
            StructureKind.CLASS -> fitObject(d, v as? JsonObject ?: return null)
            StructureKind.LIST -> (v as? JsonArray)?.let { a -> JsonArray(a.mapNotNull { fit(d.getElementDescriptor(0), it) }) }
            // maps, enums, polymorphic and raw JsonElement fields: left to the decoder as they are
            else -> v
        }
    }

    private fun fitObject(d: SerialDescriptor, o: JsonObject): JsonObject? {
        val out = LinkedHashMap<String, JsonElement>()
        for (i in 0 until d.elementsCount) {
            val name = d.getElementName(i)
            val kept = o[name]?.let { fit(d.getElementDescriptor(i), it) }
            when {
                kept != null -> out[name] = kept
                d.isElementOptional(i) -> Unit                        // takes its default
                d.getElementDescriptor(i).isNullable -> out[name] = JsonNull
                else -> return null                                   // a required field is missing or unusable
            }
        }
        return JsonObject(out)
    }
}
