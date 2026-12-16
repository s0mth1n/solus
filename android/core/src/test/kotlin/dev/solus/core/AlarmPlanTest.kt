package dev.solus.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

/**
 * The two decisions an exact alarm gets wrong silently: arming for a time that
 * is not a wake, and reporting a fire as if it were on time.
 */
class AlarmPlanTest {

    private val now = 1_767_000_000_000L          // some fixed instant
    private val minute = 60_000L
    private val hour = 60 * minute

    @Test
    fun a_time_ahead_is_armed() {
        assertEquals(now + 5 * minute, AlarmPlan.next(now, now + 5 * minute))
    }

    @Test
    fun a_time_in_the_past_is_not_armed() {
        // arming in the past fires immediately, and the app would then report
        // a wake that never happened
        assertNull(AlarmPlan.next(now, now - minute))
        assertNull(AlarmPlan.next(now, now))
    }

    @Test
    fun nothing_stored_arms_nothing() {
        assertNull(AlarmPlan.next(now, null))
        assertNull(AlarmPlan.next(now, 0L))
        assertNull(AlarmPlan.next(now, -1L))
    }

    @Test
    fun a_time_more_than_a_day_out_is_treated_as_stale() {
        assertEquals(now + AlarmPlan.MAX_AHEAD_MS,
            AlarmPlan.next(now, now + AlarmPlan.MAX_AHEAD_MS))
        assertNull(AlarmPlan.next(now, now + AlarmPlan.MAX_AHEAD_MS + 1))
    }

    @Test
    fun an_overnight_alarm_is_still_armed() {
        // 07:00 set at 23:00 is eight hours out. The horizon has to be a real
        // day: a shorter one drops the alarm silently and the phone just never
        // wakes, which is the failure that looks like nothing at all.
        assertEquals(now + 8 * hour, AlarmPlan.next(now, now + 8 * hour))
        assertNull(AlarmPlan.next(now, now + 25 * hour))
    }

    @Test
    fun the_grace_window_is_a_minute_stated_in_absolute_terms() {
        // Written as seconds on purpose, not as the constant. Stated in terms
        // of the constant, every assertion moves with it and the window can be
        // changed to zero without a single test noticing.
        assertEquals("on_time", AlarmPlan.outcome(now, now + 30_000L))
        assertEquals("late", AlarmPlan.outcome(now, now + 90_000L))
    }

    @Test
    fun a_fire_inside_the_grace_window_is_on_time() {
        assertEquals("on_time", AlarmPlan.outcome(now, now))
        assertEquals("on_time", AlarmPlan.outcome(now, now + AlarmPlan.LATE_GRACE_MS))
    }

    @Test
    fun a_fire_past_the_grace_window_is_late() {
        assertEquals("late", AlarmPlan.outcome(now, now + AlarmPlan.LATE_GRACE_MS + 1))
        assertEquals("late", AlarmPlan.outcome(now, now + 2 * hour))
    }

    @Test
    fun a_fire_for_a_time_already_replaced_is_missed() {
        assertEquals("missed", AlarmPlan.outcome(now, now - minute))
        assertEquals("unscheduled", AlarmPlan.outcome(null, now))
    }

    @Test
    fun the_report_carries_the_wake_the_outcome_and_the_count() {
        val r = AlarmPlan.report(now, now + 2 * hour, 3)
        assertEquals(now, r["alarm_at"])
        assertEquals(now + 2 * hour, r["alarm_fired_at"])
        assertEquals("late", r["alarm_outcome"])
        assertEquals(3, r["alarm_count"])
    }

    @Test
    fun the_outcome_of_the_last_fire_survives_having_nothing_armed() {
        // After a fire the app clears the armed time, because the time it was
        // armed for is now in the past. The outcome still has to describe that
        // fire: read off the next wake instead, a late fire reports "missed".
        val r = AlarmPlan.report(now, now + 20 * minute, 1, nextAt = null)
        assertEquals("late", r["alarm_outcome"])
        assertFalse(r.containsKey("alarm_next"))
    }

    @Test
    fun the_report_says_what_is_armed_now_as_well_as_what_fired() {
        val r = AlarmPlan.report(now, now, 2, nextAt = now + 9 * hour)
        assertEquals("on_time", r["alarm_outcome"])
        assertEquals(now + 9 * hour, r["alarm_next"])
    }

    @Test
    fun a_negative_count_reads_as_zero_not_as_a_number_below_it() {
        assertEquals(0, AlarmPlan.report(null, null, -4)["alarm_count"])
        assertTrue(AlarmPlan.report(null, null, 0).containsKey("alarm_count"))
    }

    @Test
    fun a_late_wake_says_how_late_and_when_it_was_due() {
        val note = AlarmPlan.lateNote(now, now + 160 * minute, "the 07:00 report")
        assertTrue(note.contains("about 160 minutes late"), note)
        assertTrue(note.contains("asleep"), note)
    }

    @Test
    fun an_on_time_wake_says_nothing() {
        assertEquals("", AlarmPlan.lateNote(now, now))
        assertEquals("", AlarmPlan.lateNote(null, now))
    }

    @Test
    fun the_clock_is_two_digits_each_side() {
        val midnight = 0L
        assertEquals("00:00", AlarmPlan.clock(midnight))
        assertEquals("07:05", AlarmPlan.clock(7 * hour + 5 * minute))
    }
}
