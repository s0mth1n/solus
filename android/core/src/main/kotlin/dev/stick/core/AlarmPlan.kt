package dev.stick.core

/**
 * When the phone should be woken, and what it says afterwards.
 *
 * The app had no way to be woken at a time it was told about: the agent's own
 * loop is frozen by Doze a few minutes after the screen goes idle, so work
 * scheduled for 07:00 fired whenever something else happened to wake the
 * process. An exact alarm fixes that, and an exact alarm needs two decisions
 * that can be got wrong silently - when to arm next, and what to report after
 * a fire - so both live here, free of Android, where they can be tested
 * without a phone.
 *
 * The rule this encodes: a stored time that is in the past is not a reason to
 * arm an alarm in the past (Android fires it immediately and the app then
 * reports a fire that was never a wake), and a time more than a day out is
 * dropped rather than trusted, because a stale time that far out is a bug
 * upstream and waking the phone for it is worse than not waking it.
 */
object AlarmPlan {

    /** A day. A time further out than this is treated as stale, not scheduled. */
    const val MAX_AHEAD_MS: Long = 24L * 60 * 60 * 1000

    /** How late an alarm may be before it is reported as missed rather than fired. */
    const val LATE_GRACE_MS: Long = 60L * 1000

    /** Clock skew allowed on the early side. An alarm cannot fire before the
     * time it was set for, so anything earlier than this is a fire for a time
     * that has since been replaced, not an early wake. */
    const val SKEW_MS: Long = 5L * 1000

    /**
     * The next time to arm, or null when nothing should be armed.
     *
     * @param now the clock, in epoch millis
     * @param at the stored time the caller asked for, or null
     */
    fun next(now: Long, at: Long?): Long? {
        if (at == null || at <= 0L) return null
        val ahead = at - now
        if (ahead <= 0L) return null              // in the past: not a wake
        if (ahead > MAX_AHEAD_MS) return null     // stale, not scheduled
        return at
    }

    /**
     * What the fire at [firedAt] means for a wake that was due at [dueAt].
     *
     * `on_time` is a real wake. `late` is a wake the system delayed past the
     * grace window - it still ran, and saying so is the difference between
     * "your 07:00 fired" and "your 07:00 fired at 09:40 because the phone was
     * asleep", which is what a person needs to know when a reminder looks
     * wrong. `missed` is an alarm that arrived for a time already replaced.
     */
    fun outcome(dueAt: Long?, firedAt: Long?): String = when {
        dueAt == null || dueAt <= 0L -> "unscheduled"
        firedAt == null || firedAt <= 0L -> "missed"
        firedAt < dueAt - SKEW_MS -> "missed"
        firedAt - dueAt <= LATE_GRACE_MS -> "on_time"
        else -> "late"
    }

    /**
     * What the app reports back over the command socket, so the agent can see
     * the wake happened without the app having to reach into it: the time it
     * was armed for, the time it fired, how it landed, and how many times it
     * has fired since the app was installed. The count is what makes a
     * repeating problem visible - one late wake is the phone, twelve is the
     * schedule.
     *
     * [armedFor] is the time the last fire was due for, not the time currently
     * armed: after a fire that time is in the past and is cleared, and reading
     * the outcome off whatever is armed next would call a late wake "missed".
     * [nextAt] is what is armed now, if anything.
     */
    fun report(armedFor: Long?, firedAt: Long?, count: Int,
               nextAt: Long? = null): Map<String, Any> {
        val out = LinkedHashMap<String, Any>()
        if (armedFor != null && armedFor > 0L) out["alarm_at"] = armedFor
        if (firedAt != null && firedAt > 0L) {
            out["alarm_fired_at"] = firedAt
            out["alarm_outcome"] = outcome(armedFor, firedAt)
        }
        if (nextAt != null && nextAt > 0L) out["alarm_next"] = nextAt
        out["alarm_count"] = if (count < 0) 0 else count
        return out
    }

    /**
     * The line a person reads when a scheduled wake came back late.
     *
     * Returns "" when there is nothing worth saying: an on-time fire needs no
     * announcement, and an unscheduled one is not his business.
     */
    fun lateNote(armedFor: Long?, firedAt: Long?, what: String = "work"): String {
        if (outcome(armedFor, firedAt) != "late") return ""
        val due = armedFor ?: return ""
        val fired = firedAt ?: return ""
        val lateMin = ((fired - due) / 60000L)
        val label = what.ifBlank { "work" }
        return "The phone was asleep, so the $label due at " +
            clock(due) + " started at " + clock(fired) +
            " - about $lateMin minutes late."
    }

    /** "07:05" in the device's own zone, for the notes above. */
    fun clock(epochMs: Long): String {
        val total = ((epochMs / 60000L) % (24 * 60)) + if (epochMs < 0) 24 * 60 else 0
        val h = (total / 60).toInt()
        val m = (total % 60).toInt()
        return (if (h < 10) "0$h" else "$h") + ":" + (if (m < 10) "0$m" else "$m")
    }
}
