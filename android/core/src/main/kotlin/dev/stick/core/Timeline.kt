package dev.stick.core

import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

/**
 * Day separators and the "new since you scrolled up" count for the chat list
 * (milestone 5.5).
 *
 * A separator goes before the first message of each calendar day in his zone
 * ("Today", "Yesterday", else "Mon 21 Dec"). The count is how many messages
 * from the agent arrived while he was scrolled away from the newest; it
 * resets when he is back at the bottom, and his own messages never count,
 * since he knows he sent them.
 *
 * Shape from Hermes Mobile's MessageTimestamp.kt and ChatScrollFab.kt
 * (Hy4ri/hermes-mobile, Apache-2.0); the rules are ours.
 */
object Timeline {
    sealed class Row {
        data class Day(val label: String) : Row()
        data class Message(val index: Int) : Row()
    }

    private val DAY = DateTimeFormatter.ofPattern("EEE d MMM", Locale.ENGLISH)

    fun dayLabel(epochMs: Long, zone: ZoneId, nowMs: Long): String {
        val d = Instant.ofEpochMilli(epochMs).atZone(zone).toLocalDate()
        val today = Instant.ofEpochMilli(nowMs).atZone(zone).toLocalDate()
        return when (d) {
            today -> "Today"
            today.minusDays(1) -> "Yesterday"
            else -> DAY.format(d)
        }
    }

    /** The list's rows: a Day before each new day, then the messages by index. */
    fun rows(timesMs: List<Long>, zone: ZoneId, nowMs: Long): List<Row> {
        val out = mutableListOf<Row>()
        var last: LocalDate? = null
        timesMs.forEachIndexed { i, t ->
            val d = Instant.ofEpochMilli(t).atZone(zone).toLocalDate()
            if (d != last) {
                out += Row.Day(dayLabel(t, zone, nowMs))
                last = d
            }
            out += Row.Message(i)
        }
        return out
    }

    class Unseen {
        var count = 0
            private set
        private var atBottom = true

        fun scrolled(atBottom: Boolean) {
            this.atBottom = atBottom
            if (atBottom) count = 0
        }

        /** A message landed; `fromOwner` is true for his own. */
        fun arrived(fromOwner: Boolean) {
            if (!atBottom && !fromOwner) count++
        }
    }
}
