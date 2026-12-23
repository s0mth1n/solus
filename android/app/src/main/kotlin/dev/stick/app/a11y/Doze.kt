package dev.stick.app.a11y

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.PowerManager
import android.provider.Settings
import dev.stick.core.DozeExemption

/**
 * The device-idle whitelist (battery optimisation exemption) for this app (B18/B19, 12-19).
 *
 * Without it the agent's 127.0.0.1:8787 stops answering in deep Doze or after a
 * natural screen-off; the foreground service and wake lock are not enough. The
 * decisions (what counts as exempt, what to say) live in [DozeExemption]; this
 * only asks the OS and opens its screen.
 */
object Doze {

    /** Asks the OS now. Never cached: the owner can revoke it in settings at any time, and a stale true is B19. */
    fun state(c: Context): DozeExemption.State = DozeExemption.of(
        try {
            (c.getSystemService(Context.POWER_SERVICE) as? PowerManager)
                ?.isIgnoringBatteryOptimizations(c.packageName)
        } catch (_: Exception) {
            null
        }
    )

    /**
     * The intent that asks Android to exempt this package. Only fired when the owner taps the
     * button: the system dialog is the owner's to answer, and the app never asks on its own.
     */
    fun requestIntent(c: Context): Intent =
        Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${c.packageName}"))

    /** Some ROMs strip the direct dialog; the list screen still lets the owner find Stick and set it. */
    fun settingsIntent(): Intent = Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)

    /** Opens the direct request, falling back to the settings list. Returns false when neither exists. */
    fun open(c: Context, launch: (Intent) -> Unit): Boolean {
        // try/catch rather than resolveActivity: package visibility (API 30+) can hide the
        // settings activity from a query even when starting it works.
        for (i in listOf(requestIntent(c), settingsIntent())) {
            try { launch(i); return true } catch (_: ActivityNotFoundException) { } catch (_: SecurityException) { }
        }
        return false
    }
}
