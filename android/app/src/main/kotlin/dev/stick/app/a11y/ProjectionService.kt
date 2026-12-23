package dev.stick.app.a11y

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

/**
 * The foreground service a capture session must live in.
 *
 * Android 14 refuses to hand out a MediaProjection unless the app already has
 * a foreground service of type mediaProjection running, so the session cannot
 * be opened straight from the activity that got the consent: the activity
 * starts this service with the result, and the service opens the session.
 * The result intent travels in the start intent and is never stored.
 */
class ProjectionService : Service() {

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL, "Screen capture", NotificationManager.IMPORTANCE_MIN))
        val n = Notification.Builder(this, CHANNEL)
            .setContentTitle("Stick is reading the screen")
            .setSmallIcon(android.R.drawable.stat_notify_more)
            .setOngoing(true)
            .build()
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
        } else {
            startForeground(ID, n)
        }
        val code = intent?.getIntExtra(EXTRA_CODE, Activity.RESULT_CANCELED)
            ?: Activity.RESULT_CANCELED
        @Suppress("DEPRECATION")
        val data = intent?.getParcelableExtra(EXTRA_DATA) as? Intent
        if (Projection.start(this, code, data).isNotEmpty() || code != Activity.RESULT_OK) {
            // nothing to keep alive: no session was opened
            stopSelf()
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        Projection.stop()
        super.onDestroy()
    }

    companion object {
        private const val CHANNEL = "stick_capture"
        private const val ID = 3
        private const val EXTRA_CODE = "result_code"
        private const val EXTRA_DATA = "result_data"

        fun start(c: Context, resultCode: Int, data: Intent) {
            val i = Intent(c, ProjectionService::class.java)
                .putExtra(EXTRA_CODE, resultCode)
                .putExtra(EXTRA_DATA, data)
            c.startForegroundService(i)
        }
    }
}
