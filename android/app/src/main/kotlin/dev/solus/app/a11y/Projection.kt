package dev.solus.app.a11y

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.Image
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.util.Base64
import dev.solus.core.ProjectionPlan
import java.io.ByteArrayOutputStream
import java.util.concurrent.atomic.AtomicInteger

/**
 * The screen as frames, for an app that exposes no accessibility nodes.
 *
 * A tree cannot describe an app that publishes no nodes, so the only way to
 * see it is pixels: a MediaProjection session with a VirtualDisplay drawing
 * into an [ImageReader]. Android hands out no such session without his tap,
 * and it ends when the app stops, the screen locks, or he revokes it, so the
 * state lives in [ProjectionPlan] where it can be tested and the words for
 * every refusal are decided there.
 *
 * Two things this deliberately does not do. It keeps no frame: a frame is
 * encoded, returned over the socket and dropped, with no file, no log line and
 * no stored message. And it does not pretend to tap the captured display:
 * injecting input into a display other than the phone's own needs
 * INJECT_EVENTS, which is a signature permission an installed app cannot
 * hold, so [tap] says that instead of tapping the wrong screen.
 */
object Projection {

    @Volatile var state: String = ProjectionPlan.NONE
        private set

    private val generation = AtomicInteger(0)
    @Volatile private var projection: MediaProjection? = null
    @Volatile private var virtual: VirtualDisplay? = null
    @Volatile private var reader: ImageReader? = null
    @Volatile private var width = 0
    @Volatile private var height = 0
    @Volatile private var displayId = 0

    /** The consent prompt is up. */
    fun markAsked() {
        if (state != ProjectionPlan.GRANTED) state = ProjectionPlan.ASKED
    }

    /** He said no. */
    fun markRefused() {
        if (state != ProjectionPlan.GRANTED) state = ProjectionPlan.REFUSED
    }

    /**
     * Consent came back: open the session. The result intent is used here and
     * dropped; nothing about it is written down, so a restart asks him again.
     */
    fun start(c: Context, resultCode: Int, data: Intent?): String {
        if (resultCode != Activity.RESULT_OK || data == null) {
            state = ProjectionPlan.REFUSED
            return ProjectionPlan.refusal(state, false)
        }
        stop()                                    // one session at a time
        val mgr = c.getSystemService(Context.MEDIA_PROJECTION_SERVICE)
            as MediaProjectionManager
        val p = try {
            mgr.getMediaProjection(resultCode, data)
        } catch (t: Throwable) {
            null                                  // no foreground service, or revoked
        }
        if (p == null) {
            state = ProjectionPlan.REFUSED
            return ProjectionPlan.refusal(state, false)
        }
        val dm = c.resources.displayMetrics
        width = dm.widthPixels
        height = dm.heightPixels
        val gen = generation.incrementAndGet()
        p.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                // Android ended it: the screen locked, he revoked it, or
                // another capture took over. Only the live session may say so.
                if (generation.get() == gen) {
                    release()
                    state = ProjectionPlan.ENDED
                }
            }
        }, null)
        val r = ImageReader.newInstance(width, height, PixelFormat.RGBA_8888, 2)
        val v = try {
            p.createVirtualDisplay(
                "solus-capture", width, height, dm.densityDpi,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
                r.surface, null, null)
        } catch (t: Throwable) {
            null
        }
        if (v == null) {
            try { r.close() } catch (_: Throwable) { }
            try { p.stop() } catch (_: Throwable) { }
            state = ProjectionPlan.ENDED
            return ProjectionPlan.refusal(state, false)
        }
        projection = p
        reader = r
        virtual = v
        displayId = v.display?.displayId ?: 0
        state = ProjectionPlan.GRANTED
        return ""
    }

    /** What the socket answers for `display`, and what `ping` could carry. */
    fun report(): Map<String, Any> = linkedMapOf(
        "state" to state,
        "display" to displayId,
        "width" to width,
        "height" to height,
        "refusal" to ProjectionPlan.blocked(state, reader != null),
    )

    /**
     * One frame, base64 PNG, read once and dropped. Never written anywhere.
     */
    fun frame(c: Context): Map<String, Any> {
        if (state == ProjectionPlan.NONE) askForCapture(c)   // put the prompt where he can tap it
        val why = ProjectionPlan.blocked(state, reader != null)
        if (why.isNotEmpty()) return linkedMapOf("refusal" to why)
        val img = try {
            reader?.acquireLatestImage()
        } catch (t: Throwable) {
            null
        } ?: return linkedMapOf(
            "refusal" to "no frame has arrived yet; the captured display may " +
                "not have drawn anything.")
        val png = try {
            encode(img)
        } finally {
            try { img.close() } catch (_: Throwable) { }
        }
        return linkedMapOf(
            "png" to png,
            "width" to width,
            "height" to height,
            "note" to ProjectionPlan.frameNote(width, height),
        )
    }

    private fun encode(img: Image): String {
        val plane = img.planes[0]
        val rowPad = plane.rowStride - plane.pixelStride * img.width
        // the buffer's rows can be padded past the visible width; copy with the
        // padding and crop, or the picture comes out sheared
        val padded = Bitmap.createBitmap(
            img.width + rowPad / plane.pixelStride, img.height,
            Bitmap.Config.ARGB_8888)
        padded.copyPixelsFromBuffer(plane.buffer)
        val bmp = Bitmap.createBitmap(padded, 0, 0, img.width, img.height)
        val out = ByteArrayOutputStream()
        bmp.compress(Bitmap.CompressFormat.PNG, 100, out)
        padded.recycle()
        bmp.recycle()
        return Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP)
    }

    /**
     * A tap on the captured display, or the reason it cannot be delivered.
     * Empty string means it was injected.
     */
    fun tap(c: Context, x: Float, y: Float): String {
        val live = state == ProjectionPlan.GRANTED && displayId > 0
        val canInject = c.checkSelfPermission("android.permission.INJECT_EVENTS") ==
            PackageManager.PERMISSION_GRANTED
        val why = ProjectionPlan.tapRefusal(live, canInject)
        if (why.isNotEmpty()) return why
        return try {
            val im = c.getSystemService(Context.INPUT_SERVICE)
                as android.hardware.input.InputManager
            val now = android.os.SystemClock.uptimeMillis()
            val down = android.view.MotionEvent.obtain(
                now, now, android.view.MotionEvent.ACTION_DOWN, x, y, 0)
            val up = android.view.MotionEvent.obtain(
                now, now + 40, android.view.MotionEvent.ACTION_UP, x, y, 0)
            down.setDisplayId(displayId)
            up.setDisplayId(displayId)
            val ok = im.injectInputEvent(
                down, android.hardware.input.InputManager.INJECT_INPUT_EVENT_MODE_ASYNC) &&
                im.injectInputEvent(
                    up, android.hardware.input.InputManager.INJECT_INPUT_EVENT_MODE_ASYNC)
            down.recycle()
            up.recycle()
            if (ok) "" else "the tap was not accepted by the input system."
        } catch (t: Throwable) {
            "the tap could not be injected: ${t.javaClass.simpleName}"
        }
    }

    /** Ask him for a session with a notification he taps. Nothing starts without it. */
    fun askForCapture(c: Context) {
        markAsked()
        val nm = c.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.createNotificationChannel(
            NotificationChannel(ASK_CHANNEL, "Screen capture",
                NotificationManager.IMPORTANCE_DEFAULT))
        val open = PendingIntent.getActivity(
            c, 41, Intent(c, ScreenCaptureActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_UPDATE_CURRENT or
                (if (Build.VERSION.SDK_INT >= 23) PendingIntent.FLAG_IMMUTABLE else 0))
        val n = Notification.Builder(c, ASK_CHANNEL)
            .setContentTitle("Solus wants to read the screen")
            .setContentText("Tap to allow screen capture for this session.")
            .setSmallIcon(android.R.drawable.stat_notify_more)
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        nm.notify(ASK_ID, n)
    }

    fun stop() {
        generation.incrementAndGet()
        release()
        if (state == ProjectionPlan.GRANTED) state = ProjectionPlan.ENDED
    }

    private fun release() {
        try { virtual?.release() } catch (_: Throwable) { }
        try { reader?.close() } catch (_: Throwable) { }
        try { projection?.stop() } catch (_: Throwable) { }
        virtual = null
        reader = null
        projection = null
        displayId = 0
    }

    private const val ASK_CHANNEL = "solus_capture_ask"
    private const val ASK_ID = 2
}
