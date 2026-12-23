package dev.stick.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class ToolStepsTest {
    private var seq = 0L
    private fun ev(type: String) = AgentEvent(seq = ++seq, type = type)
    private fun tool(name: String, ok: Boolean?, id: String? = null, args: String? = null,
                     result: String? = null, exit: Int? = null, title: String? = null) =
        AgentEvent(seq = ++seq, type = "tool_call", name = name, ok = ok, callId = id,
                   args = args, result = result, exitCode = exit, title = title)

    @Test fun aStartedToolAndItsResultAreOneStep() {
        val t = ToolSteps()
        t.apply(ev("turn_start"))
        t.apply(tool("shell", null, "c1-1", args = "ls -la /srv"))
        assertEquals(ToolSteps.State.RUNNING, t.all.single().state)
        t.apply(tool("shell", true, "c1-1", args = "ls -la /srv", result = "total 8\ndrwx", exit = 0))
        val s = t.all.single()
        assertEquals(ToolSteps.State.OK, s.state)
        assertEquals("shell: ls -la /srv", s.header)
        assertEquals("total 8", s.preview)
        assertEquals(0, s.exitCode)
    }

    @Test fun aFailedToolSaysFailed() {
        val t = ToolSteps()
        t.apply(tool("web_fetch", null, "c2-1", args = "https://example.org"))
        t.apply(tool("web_fetch", false, "c2-1", result = "error: 404 not found"))
        assertEquals(ToolSteps.State.FAILED, t.all.single().state)
        assertEquals("error: 404 not found", t.all.single().preview)
    }

    @Test fun anOlderServerWithNoCallIdStillGetsOneStepPerTool() {
        val t = ToolSteps()
        t.apply(tool("browser_open", true, result = "Opened the page"))
        t.apply(tool("browser_open", true, result = "Opened it again"))
        assertEquals(2, t.all.size)
        assertTrue(t.all.all { it.state == ToolSteps.State.OK })
    }

    @Test fun aSkillLoadReadsAsTheSkill() {
        val t = ToolSteps()
        t.apply(tool("skill_load", true, "c3-1", title = "invoice"))
        assertEquals("Loaded the skill: invoice", t.all.single().header)
    }

    @Test fun aStepStillRunningAtTurnEndIsNotShownAsDone() {
        val t = ToolSteps()
        t.apply(tool("shell", null, "c4-1", args = "sleep 100"))
        assertTrue(t.apply(ev("turn_end")))
        assertEquals(ToolSteps.State.UNFINISHED, t.all.single().state)
    }

    @Test fun aNewTurnStartsAFreshList() {
        val t = ToolSteps()
        t.apply(tool("shell", true, "c5-1"))
        t.apply(ev("turn_start"))
        assertTrue(t.all.isEmpty())
    }

    @Test fun otherEventsLeaveTheStepsAlone() {
        val t = ToolSteps()
        t.apply(tool("shell", true, "c6-1"))
        assertFalse(t.apply(AgentEvent(seq = ++seq, type = "delta", text = "x")))
        assertFalse(t.apply(AgentEvent(seq = ++seq, type = "reply", text = "done")))
        assertEquals(1, t.all.size)
    }

    @Test fun longTextIsCutShortForTheBubble() {
        val long = "x".repeat(500)
        val t = ToolSteps()
        t.apply(tool("shell", true, "c7-1", args = long, result = long))
        val s = t.all.single()
        assertTrue(s.preview.length <= ToolSteps.PREVIEW_CHARS, s.preview)
        assertTrue(s.header.length <= "shell: ".length + ToolSteps.WHAT_CHARS, s.header)
    }

    @Test fun theWireFieldsDecode() {
        val e = TolerantJson.decode(AgentEvent.serializer(), """{"seq":9,"type":"tool_call","name":"shell","ok":true,"call_id":"c1-2","args":"ls","result":"a","exit_code":0,"truncated":false}""")
        assertEquals("c1-2", e?.callId)
        assertEquals(0, e?.exitCode)
        assertEquals("ls", e?.args)
    }
}
