package dev.solus.app.a11y

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * The alarm fired: record it, wake the process, and arm the next one.
 *
 * Recording first is deliberate. The rest can fail - the service can refuse to
 * start, the agent can be busy - and if the record came last, a wake that
 * arrived but could not be used would look exactly like a wake that never
 * arrived. The order means the agent always sees the fire, and can say the
 * process was not woken rather than being silent about both.
 */
class AlarmReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, intent: Intent?) {
        if (intent?.action != ACTION_FIRE) return
        Alarms.record(c)
        try {
            KeepAliveService.start(c)      // unfreezes the process for the turn
        } catch (_: Throwable) {
            // the record above stands: the wake happened, the service did not
        }
        Alarms.rearm(c)
    }

    companion object {
        const val ACTION_FIRE = "dev.solus.app.ALARM_FIRE"
    }
}
