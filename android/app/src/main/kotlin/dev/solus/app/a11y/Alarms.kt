package dev.solus.app.a11y

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import dev.solus.app.Prefs
import dev.solus.core.AlarmPlan

/**
 * The exact alarm that wakes the app for work due at a time it was told about.
 *
 * Without it the process is frozen by Doze a few minutes after the screen goes
 * idle, so a reminder set for 07:00 fired whenever something else happened to
 * wake the phone - and after a reboot nothing was armed at all. The decisions
 * (is this time a wake? how did the fire land?) live in [AlarmPlan] where they
 * can be tested without a device; this is the Android half: arm, cancel,
 * re-arm after a reboot, and record the fire so the agent can see it happened.
 *
 * The state is kept in [Prefs] so it survives the process being killed, which
 * is the whole point: an alarm whose due time only lives in memory is an alarm
 * that a reboot forgets.
 */
object Alarms {
    const val KEY_AT = "alarm_at"            // epoch ms we are armed for
    const val KEY_DUE = "alarm_due_at"       // epoch ms the last fire was due for
    const val KEY_FIRED = "alarm_fired_at"   // epoch ms of the last fire
    const val KEY_COUNT = "alarm_count"      // fires since install
    const val KEY_EXACT = "alarm_exact"      // whether the system took it exactly
    private const val REQ = 7711

    private fun pending(c: Context): PendingIntent {
        val i = Intent(c, AlarmReceiver::class.java).setAction(AlarmReceiver.ACTION_FIRE)
        var flags = PendingIntent.FLAG_UPDATE_CURRENT
        if (Build.VERSION.SDK_INT >= 23) flags = flags or PendingIntent.FLAG_IMMUTABLE
        return PendingIntent.getBroadcast(c, REQ, i, flags)
    }

    /** Arm for [at], or cancel when it is not a wake. Returns the time armed. */
    fun arm(c: Context, at: Long?, now: Long = System.currentTimeMillis()): Long? {
        val next = AlarmPlan.next(now, at)
        if (next == null) {
            cancel(c)
            return null
        }
        val am = c.getSystemService(Context.ALARM_SERVICE) as AlarmManager
        val pi = pending(c)
        val exact = Build.VERSION.SDK_INT < 31 || am.canScheduleExactAlarms()
        if (exact) {
            am.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, next, pi)
        } else {
            // the user has not granted exact alarms: still wake the process,
            // but say it may land late rather than pretending it will not
            am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, next, pi)
        }
        Prefs.setText(c, KEY_AT, next.toString())
        Prefs.setFlag(c, KEY_EXACT, exact)
        return next
    }

    fun cancel(c: Context) {
        val am = c.getSystemService(Context.ALARM_SERVICE) as AlarmManager
        am.cancel(pending(c))
        Prefs.setText(c, KEY_AT, "")
    }

    /** Re-arm from what was stored, after a reboot or after a fire. */
    fun rearm(c: Context, now: Long = System.currentTimeMillis()): Long? {
        val at = Prefs.text(c, KEY_AT).toLongOrNull()
        return arm(c, at, now)
    }

    /** A fire happened: count it, remember when, and let the process run. */
    fun record(c: Context, firedAt: Long = System.currentTimeMillis()) {
        // the due time of this fire, kept before rearm clears it: after a fire
        // the armed time is in the past, so it is cancelled, and without this
        // copy the outcome would be read off the next wake and a late fire
        // would report itself as one that never happened
        Prefs.setText(c, KEY_DUE, Prefs.text(c, KEY_AT))
        Prefs.setText(c, KEY_FIRED, firedAt.toString())
        val n = (Prefs.text(c, KEY_COUNT).toIntOrNull() ?: 0) + 1
        Prefs.setText(c, KEY_COUNT, n.toString())
    }

    /** What the command socket's ping reports, so the agent can see the wake. */
    fun report(c: Context): Map<String, Any> = AlarmPlan.report(
        armedFor = Prefs.text(c, KEY_DUE).toLongOrNull(),
        firedAt = Prefs.text(c, KEY_FIRED).toLongOrNull(),
        count = Prefs.text(c, KEY_COUNT).toIntOrNull() ?: 0,
        nextAt = Prefs.text(c, KEY_AT).toLongOrNull(),
    ).toMutableMap().also { it["alarm_exact"] = Prefs.flag(c, KEY_EXACT, true) }
}
