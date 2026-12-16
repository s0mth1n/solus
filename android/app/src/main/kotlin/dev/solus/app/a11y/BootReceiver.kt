package dev.solus.app.a11y

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * A reboot drops every alarm the app had armed, and Android does not re-arm
 * them: a phone restarted at 02:00 forgot the 07:00 it was told about. The
 * due time is kept in prefs for exactly this, and it is re-armed here before
 * the app is opened again.
 */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, intent: Intent?) {
        val a = intent?.action ?: return
        if (a != Intent.ACTION_BOOT_COMPLETED &&
            a != Intent.ACTION_MY_PACKAGE_REPLACED &&
            a != "android.intent.action.QUICKBOOT_POWERON"
        ) return
        Alarms.rearm(c)
    }
}
