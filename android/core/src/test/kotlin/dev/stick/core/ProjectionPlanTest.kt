package dev.stick.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/**
 * The words a refused frame request gets, and the rule that a frame is only
 * ever read from the session that is live now.
 *
 * These lines are pinned exactly: they are what the agent says to him, and a
 * refusal that does not name his tap leaves him with nothing to do.
 */
class ProjectionPlanTest {

    @Test
    fun a_live_session_with_a_surface_reads_frames() {
        assertTrue(ProjectionPlan.mayCapture(ProjectionPlan.GRANTED, true))
        assertEquals("", ProjectionPlan.refusal(ProjectionPlan.GRANTED, true))
    }

    @Test
    fun a_session_with_nothing_drawn_yet_is_a_wait_that_asks_nothing_of_him() {
        assertFalse(ProjectionPlan.mayCapture(ProjectionPlan.GRANTED, false))
        // it resolves on its own, so it is not a refusal: asking him to tap
        // something here would be a lie about who has to act
        assertEquals("", ProjectionPlan.refusal(ProjectionPlan.GRANTED, false))
        assertTrue(ProjectionPlan.waiting(ProjectionPlan.GRANTED, false))
        assertFalse(ProjectionPlan.needsHim(ProjectionPlan.GRANTED, false))
        val line = ProjectionPlan.blocked(ProjectionPlan.GRANTED, false)
        assertTrue(line.contains("resolves on its own"), line)
        assertTrue(line.contains("nothing for him to do"), line)
        assertFalse(line.contains("tap"), line)
        assertFalse(line.contains("Allow"), line)
    }

    @Test
    fun every_state_is_classified_as_his_or_nobodys() {
        val states = listOf(ProjectionPlan.NONE, ProjectionPlan.ASKED,
            ProjectionPlan.GRANTED, ProjectionPlan.REFUSED, ProjectionPlan.ENDED)
        for (st in states) {
            val him = ProjectionPlan.needsHim(st, false)
            val waits = ProjectionPlan.waiting(st, false)
            assertFalse(him && waits, "$st is both")
            assertTrue(him || waits || ProjectionPlan.mayCapture(st, true),
                "$st is neither his nor a wait nor readable")
            // a state that needs him always has a line, and it names his tap
            if (him) {
                val line = ProjectionPlan.refusal(st, false)
                assertTrue(line.contains("tap") || line.contains("Allow"),
                    "$st says nothing he can do: $line")
            }
        }
    }

    @Test
    fun never_asked_says_he_has_to_tap_allow() {
        assertEquals(
            "the screen cannot be read yet: he has to tap Allow on the " +
                "screen-capture prompt in Stick, and Android asks him for " +
                "every session. Nothing is captured until he does.",
            ProjectionPlan.refusal(ProjectionPlan.NONE, false))
    }

    @Test
    fun a_prompt_with_no_answer_says_the_prompt_is_waiting() {
        assertEquals(
            "the screen-capture prompt is waiting on his phone; nothing is " +
                "captured until he taps Allow.",
            ProjectionPlan.refusal(ProjectionPlan.ASKED, false))
    }

    @Test
    fun a_refusal_is_reported_as_his_choice_not_as_a_fault() {
        assertEquals(
            "he said no to screen capture on the phone, so the screen stays " +
                "unreadable until he taps Allow in Stick.",
            ProjectionPlan.refusal(ProjectionPlan.REFUSED, false))
    }

    @Test
    fun an_ended_session_says_why_and_what_fixes_it() {
        assertEquals(
            "the screen-capture session ended (Android ends it when the app " +
                "stops or the screen locks); it needs his tap again in Stick.",
            ProjectionPlan.refusal(ProjectionPlan.ENDED, false))
    }

    @Test
    fun a_frame_from_a_session_that_is_gone_is_not_the_screen() {
        assertTrue(ProjectionPlan.current(4, 4))
        assertFalse(ProjectionPlan.current(4, 3))
        assertFalse(ProjectionPlan.current(0, 0))
    }

    @Test
    fun the_frame_note_says_it_was_not_kept() {
        assertEquals("one frame, 1080x2400, read once and dropped",
            ProjectionPlan.frameNote(1080, 2400))
    }

    @Test
    fun a_tap_on_the_captured_display_names_the_permission_it_cannot_have() {
        assertTrue(ProjectionPlan.tapRefusal(false, false).contains("no capture session"))
        val why = ProjectionPlan.tapRefusal(true, false)
        assertTrue(why.contains("INJECT_EVENTS"), why)
        assertTrue(why.contains("normal tap path"), why)
        // even with the permission, this build cannot inject: the calls are
        // not in the public SDK, so it says that rather than reporting a tap
        // that never happened
        val withPerm = ProjectionPlan.tapRefusal(true, true)
        assertTrue(withPerm.contains("not in the public SDK"), withPerm)
    }
}
