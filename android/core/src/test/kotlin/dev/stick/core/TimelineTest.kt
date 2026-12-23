package dev.stick.core

import java.time.ZoneId
import java.time.ZonedDateTime
import kotlin.test.Test
import kotlin.test.assertEquals

class TimelineTest {
    private val ist = ZoneId.of("Asia/Kolkata")
    private fun at(y: Int, mo: Int, d: Int, h: Int) =
        ZonedDateTime.of(y, mo, d, h, 0, 0, 0, ist).toInstant().toEpochMilli()
    private val now = at(2026, 12, 23, 18)

    @Test fun aSeparatorGoesBeforeEachNewDayInHisZone() {
        val times = listOf(at(2026, 12, 21, 9), at(2026, 12, 21, 22),
                           at(2026, 12, 22, 8), at(2026, 12, 23, 10), at(2026, 12, 23, 11))
        val rows = Timeline.rows(times, ist, now)
        val days = rows.filterIsInstance<Timeline.Row.Day>().map { it.label }
        assertEquals(listOf("Mon 21 Dec", "Yesterday", "Today"), days)
        assertEquals(times.size + 3, rows.size)
    }

    @Test fun midnightIsHisMidnightNotUtc() {
        // 00:30 IST on the 23rd is still the 22nd in UTC
        val t = at(2026, 12, 23, 0) + 30 * 60_000
        assertEquals("Today", Timeline.dayLabel(t, ist, now))
    }

    @Test fun theNewCountIsOnlyTheAgentsMessagesWhileHeIsAway() {
        val u = Timeline.Unseen()
        u.arrived(fromOwner = false)
        assertEquals(0, u.count)            // at the bottom: he sees it
        u.scrolled(atBottom = false)
        u.arrived(fromOwner = false)
        u.arrived(fromOwner = true)
        u.arrived(fromOwner = false)
        assertEquals(2, u.count)
        u.scrolled(atBottom = true)
        assertEquals(0, u.count)
    }
}
