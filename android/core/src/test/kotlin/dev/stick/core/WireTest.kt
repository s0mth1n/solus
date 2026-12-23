package dev.stick.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject

class WireTest {
    private val echo: (String, JsonObject) -> JsonObject = { m, p ->
        if (m == "boom") throw IllegalStateException("exploded")
        buildJsonObject { put("method", JsonPrimitive(m)); put("n", p["n"] ?: JsonPrimitive(0)) }
    }

    @Test fun goodCall() {
        val o = Wire.handle("""{"token":"t","id":7,"method":"ping","params":{"n":3}}""", "t", echo)
        assertFalse(o.close)
        assertEquals("""{"id":7,"ok":true,"result":{"method":"ping","n":3}}""", o.reply)
    }

    @Test fun badTokenClosesConnection() {
        val o = Wire.handle("""{"token":"x","id":1,"method":"ping"}""", "t", echo)
        assertTrue(o.close)
        assertEquals("""{"id":1,"ok":false,"error":"bad token"}""", o.reply)
    }

    @Test fun emptyServerTokenRejectsEverything() {
        assertTrue(Wire.handle("""{"token":"","id":1,"method":"ping"}""", "", echo).close)
    }

    @Test fun malformedLineKeepsConnection() {
        val o = Wire.handle("not json", "t", echo)
        assertFalse(o.close)
        assertTrue(o.reply.contains("bad request"))
    }

    @Test fun handlerErrorIsReported() {
        val o = Wire.handle("""{"token":"t","id":2,"method":"boom"}""", "t", echo)
        assertFalse(o.close)
        assertEquals("""{"id":2,"ok":false,"error":"exploded"}""", o.reply)
    }

    @Test fun missingMethod() {
        assertTrue(Wire.handle("""{"token":"t","id":3}""", "t", echo).reply.contains("missing method"))
    }
}

class WireMalformedFieldsTest {
    private val echo: (String, JsonObject) -> JsonObject = { m, _ -> buildJsonObject { put("method", JsonPrimitive(m)) } }

    // A field of the wrong JSON kind used to throw out of handle(): the caller's catch then
    // dropped the connection with no reply line at all (12-19).
    @Test fun objectTokenIsABadTokenReplyNotAThrow() {
        val o = Wire.handle("""{"token":{"t":1},"id":1,"method":"ping"}""", "t", echo)
        assertTrue(o.close)
        assertEquals("""{"id":1,"ok":false,"error":"bad token"}""", o.reply)
    }

    @Test fun arrayTokenIsABadTokenReplyNotAThrow() {
        val o = Wire.handle("""{"token":["t"],"id":2,"method":"ping"}""", "t", echo)
        assertTrue(o.close)
        assertTrue(o.reply.contains("bad token"))
    }

    @Test fun objectMethodIsMissingMethodNotAThrow() {
        val o = Wire.handle("""{"token":"t","id":3,"method":{"name":"tap"}}""", "t", echo)
        assertFalse(o.close)
        assertEquals("""{"id":3,"ok":false,"error":"missing method"}""", o.reply)
    }

    @Test fun nullTokenAndMethodStillBehave() {
        assertTrue(Wire.handle("""{"token":null,"id":4,"method":"ping"}""", "t", echo).close)
        assertTrue(Wire.handle("""{"token":"t","id":5,"method":null}""", "t", echo).reply.contains("missing method"))
    }
}
