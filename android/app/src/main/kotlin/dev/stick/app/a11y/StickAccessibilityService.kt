package dev.stick.app.a11y

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Path
import android.graphics.Rect
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.util.Base64
import android.view.Display
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import dev.stick.app.Prefs
import dev.stick.app.SecureStore
import dev.stick.core.DozeExemption
import dev.stick.core.ProjectionPlan
import java.io.ByteArrayOutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull

/** The phone's eyes and hands. Commands arrive from [CommandServer] on a worker thread. */
class StickAccessibilityService : AccessibilityService() {
    private var server: CommandServer? = null
    private var awake: PowerManager.WakeLock? = null

    override fun onServiceConnected() {
        instance = this
        server?.stop() // rebind after a crash or force-stop: never run two listeners
        server = CommandServer({ Prefs.phoneToken(this) }) { m, p -> handle(m, p) }.also { it.start() }
        KeepAliveService.start(this) // keep the process alive so the socket survives idle/doze
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) = Unit
    override fun onInterrupt() = Unit

    override fun onUnbind(intent: Intent?): Boolean {
        instance = null
        server?.stop()
        keepAwake(false)
        KeepAliveService.stop(this)
        return super.onUnbind(intent)
    }

    private fun JsonObject.dbl(k: String): Double =
        this[k]?.jsonPrimitive?.doubleOrNull ?: throw IllegalArgumentException("missing $k")
    private fun JsonObject.str(k: String): String =
        this[k]?.jsonPrimitive?.content ?: throw IllegalArgumentException("missing $k")
    private fun JsonObject.lng(k: String, d: Long): Long = this[k]?.jsonPrimitive?.longOrNull ?: d
    private fun JsonObject.bool(k: String, d: Boolean): Boolean = this[k]?.jsonPrimitive?.booleanOrNull ?: d

    fun handle(method: String, p: JsonObject): JsonObject {
        if (method != "ping" && !Prefs.flag(this, Prefs.PHONE_CONTROL, true))
            throw IllegalStateException("phone control is turned off in Stick Services")
        return dispatch(method, p)
    }

    private fun dispatch(method: String, p: JsonObject): JsonObject = when (method) {
        "ping" -> buildJsonObject {
            put("version", JsonPrimitive("0.2.0")); put("sdk", JsonPrimitive(android.os.Build.VERSION.SDK_INT))
            // THE WAKE IS PART OF THE ANSWER (row 70): the agent can see that
            // the alarm fired, when it was due and how it landed, without the
            // app having to reach into it. An alarm that fires invisibly is
            // one nobody can tell from one that never fired.
            for ((k, v) in Alarms.report(this@StickAccessibilityService)) {
                when (v) {
                    is Int -> put(k, JsonPrimitive(v))
                    is Boolean -> put(k, JsonPrimitive(v))
                    is Long -> put(k, JsonPrimitive(v))
                    else -> put(k, JsonPrimitive(v.toString()))
                }
            }
            // B19 (12-19): the OS's own answer, read now; left out when it could not be read,
            // so the agent never sees exempt unless Android said so.
            DozeExemption.reportValue(Doze.state(this@StickAccessibilityService))
                ?.let { put("battery_exempt", JsonPrimitive(it)) }
        }
        "arm" -> buildJsonObject {
            // the agent says when the next work is due; null or a past time
            // cancels rather than arming an alarm that fires at once
            val at = p["at"]?.jsonPrimitive?.longOrNull
            val got = Alarms.arm(this@StickAccessibilityService, at)
            put("armed", JsonPrimitive(got != null))
            if (got != null) put("at", JsonPrimitive(got))
        }
        "display" -> buildJsonObject {
            // what the capture session is doing, and the words for why it
            // cannot be used when it cannot: the agent says those, not this
            for ((k, v) in Projection.report()) any(k, v)
        }
        "display_ask" -> {
            // the prompt is his to answer; this only puts it in front of him
            Projection.askForCapture(this)
            buildJsonObject {
                put("refusal", JsonPrimitive(
                    ProjectionPlan.refusal(ProjectionPlan.ASKED, false)))
            }
        }
        "frame" -> buildJsonObject { for ((k, v) in Projection.frame(this@StickAccessibilityService)) any(k, v) }
        "display_tap" -> {
            val why = Projection.tap(this, p.dbl("x").toFloat(), p.dbl("y").toFloat())
            buildJsonObject {
                put("done", JsonPrimitive(why.isEmpty()))
                if (why.isNotEmpty()) put("reason", JsonPrimitive(why))
            }
        }
        "tree" -> buildJsonObject { put("elements", tree()); put("package", JsonPrimitive(foreground())) }
        "tap" -> done(tap(p.dbl("x"), p.dbl("y"), p.lng("ms", 50)))
        "swipe" -> done(swipe(p.dbl("x1"), p.dbl("y1"), p.dbl("x2"), p.dbl("y2"), p.lng("ms", 300)))
        "text" -> done(setText(p.str("text"), p.bool("append", false)))
        "global" -> done(global(p.str("action")))
        "screenshot" -> buildJsonObject { put("png", JsonPrimitive(screenshot())) }
        "launch" -> done(launch(p.str("package")))
        "stop" -> {
            val ok = stopApp(p.str("package"))
            buildJsonObject {
                put("done", JsonPrimitive(ok))
                if (!ok) put("reason", JsonPrimitive(stopReason.ifEmpty { "unknown" }))
            }
        }
        "unlock" -> done(unlock())
        "relock" -> done(performGlobalAction(GLOBAL_ACTION_LOCK_SCREEN))
        "locked" -> buildJsonObject {
            val km = getSystemService(Context.KEYGUARD_SERVICE) as android.app.KeyguardManager
            put("locked", JsonPrimitive(km.isKeyguardLocked))
        }
        "awake" -> { keepAwake(p.bool("enabled", true)); buildJsonObject { put("enabled", JsonPrimitive(awake != null)) } }
        else -> throw IllegalArgumentException("unknown method $method")
    }

    private fun done(ok: Boolean) = buildJsonObject { put("done", JsonPrimitive(ok)) }

    /** Put a value whose type is only known at runtime into a reply. */
    private fun kotlinx.serialization.json.JsonObjectBuilder.any(k: String, v: Any) {
        when (v) {
            is Int -> put(k, JsonPrimitive(v))
            is Boolean -> put(k, JsonPrimitive(v))
            is Long -> put(k, JsonPrimitive(v))
            else -> put(k, JsonPrimitive(v.toString()))
        }
    }

    private fun foreground(): String = rootInActiveWindow?.packageName?.toString() ?: ""

    private fun tree(): JsonArray {
        val out = ArrayList<JsonElement>()
        rootInActiveWindow?.let { walk(it, out, 0) }
        return JsonArray(out)
    }

    private fun walk(n: AccessibilityNodeInfo?, out: MutableList<JsonElement>, depth: Int) {
        if (n == null || depth > 60) return
        val text = n.text?.toString().orEmpty()
        val desc = n.contentDescription?.toString().orEmpty()
        val acts = n.isClickable || n.isLongClickable || n.isScrollable || n.isEditable
        if (text.isNotEmpty() || desc.isNotEmpty() || acts) {
            val b = Rect().also { n.getBoundsInScreen(it) }
            if (n.isVisibleToUser && b.width() > 0 && b.height() > 0) {
                out.add(buildJsonObject {
                    put("text", JsonPrimitive(text))
                    put("desc", JsonPrimitive(desc))
                    put("id", JsonPrimitive(n.viewIdResourceName.orEmpty()))
                    put("class", JsonPrimitive(n.className?.toString().orEmpty()))
                    put("bounds", JsonArray(listOf(b.left, b.top, b.right, b.bottom).map { JsonPrimitive(it) }))
                    put("click", JsonPrimitive(n.isClickable))
                    put("edit", JsonPrimitive(n.isEditable))
                    put("scroll", JsonPrimitive(n.isScrollable))
                    put("focus", JsonPrimitive(n.isFocused))
                })
            }
        }
        for (i in 0 until n.childCount) walk(n.getChild(i), out, depth + 1)
    }

    private fun gesture(path: Path, ms: Long): Boolean {
        val g = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(path, 0, maxOf(1L, ms))).build()
        val latch = CountDownLatch(1)
        val ok = AtomicReference(false)
        val sent = dispatchGesture(g, object : GestureResultCallback() {
            override fun onCompleted(d: GestureDescription?) { ok.set(true); latch.countDown() }
            override fun onCancelled(d: GestureDescription?) { latch.countDown() }
        }, null)
        if (!sent) return false
        latch.await(ms + 2000, TimeUnit.MILLISECONDS)
        return ok.get()
    }

    private fun tap(x: Double, y: Double, ms: Long): Boolean =
        gesture(Path().apply { moveTo(x.toFloat(), y.toFloat()) }, ms)

    private fun swipe(x1: Double, y1: Double, x2: Double, y2: Double, ms: Long): Boolean =
        gesture(Path().apply { moveTo(x1.toFloat(), y1.toFloat()); lineTo(x2.toFloat(), y2.toFloat()) }, ms)

    private fun setText(s: String, append: Boolean): Boolean {
        val f = rootInActiveWindow?.findFocus(AccessibilityNodeInfo.FOCUS_INPUT) ?: return false
        val hint = f.hintText?.toString()
        val shown = f.text?.toString()
        val cur = if (shown == null || shown == hint) "" else shown
        val args = Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, if (append) cur + s else s)
        }
        return f.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
    }

    private fun global(a: String): Boolean = performGlobalAction(
        when (a) {
            "back" -> GLOBAL_ACTION_BACK
            "home" -> GLOBAL_ACTION_HOME
            "recents" -> GLOBAL_ACTION_RECENTS
            "notifications" -> GLOBAL_ACTION_NOTIFICATIONS
            "quicksettings" -> GLOBAL_ACTION_QUICK_SETTINGS
            "power" -> GLOBAL_ACTION_POWER_DIALOG
            "lock" -> GLOBAL_ACTION_LOCK_SCREEN
            else -> throw IllegalArgumentException("unknown global action $a")
        }
    )

    private fun screenshot(): String {
        val latch = CountDownLatch(1)
        val bmp = AtomicReference<Bitmap?>(null)
        val err = AtomicReference(0)
        takeScreenshot(Display.DEFAULT_DISPLAY, mainExecutor, object : TakeScreenshotCallback {
            override fun onSuccess(r: ScreenshotResult) {
                val hw = Bitmap.wrapHardwareBuffer(r.hardwareBuffer, r.colorSpace)
                if (hw != null) bmp.set(hw.copy(Bitmap.Config.ARGB_8888, false))
                r.hardwareBuffer.close()
                latch.countDown()
            }
            override fun onFailure(code: Int) { err.set(code); latch.countDown() }
        })
        val b = if (latch.await(5, TimeUnit.SECONDS)) bmp.get() else null
        checkNotNull(b) { "screenshot failed code ${err.get()}" }
        val o = ByteArrayOutputStream()
        b.compress(Bitmap.CompressFormat.PNG, 100, o)
        return Base64.encodeToString(o.toByteArray(), Base64.NO_WRAP)
    }

    private fun launch(pkg: String): Boolean {
        val i = packageManager.getLaunchIntentForPackage(pkg) ?: return false
        i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        startActivity(i)
        return true
    }

    /** Why the last [stopApp] failed; returned to the agent with done:false. */
    @Volatile private var stopReason = ""

    /**
     * Stops an app through its App info page: Force stop, then confirm. English labels only.
     * Returns true only when the page afterwards shows Force stop disabled (Android disables it
     * once the app has no running process); otherwise false with [stopReason] set.
     */
    private fun stopApp(pkg: String): Boolean {
        stopReason = ""
        startActivity(
            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, android.net.Uri.parse("package:$pkg"))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        )
        // 1. wait for the App info page and find its Force stop button
        var button: AccessibilityNodeInfo? = null
        for (i in 0 until 16) {
            Thread.sleep(400)
            button = findExact("force stop", clickableOnly = false)
            if (button != null) break
        }
        val b = button
        if (b == null) { stopReason = "App info page has no Force stop button"; performGlobalAction(GLOBAL_ACTION_HOME); return false }
        if (!b.isEnabled) { performGlobalAction(GLOBAL_ACTION_HOME); return true } // nothing running
        if (!clickNode(b)) { stopReason = "could not click Force stop"; performGlobalAction(GLOBAL_ACTION_BACK); return false }
        // 2. confirm dialog: a clickable OK / Force stop that is not the page button
        var confirmed = false
        for (i in 0 until 12) {
            Thread.sleep(350)
            val c = findExact("ok", clickableOnly = true) ?: findExact("force stop", clickableOnly = true, skip = b)
            if (c != null && clickNode(c)) { confirmed = true; break }
        }
        if (!confirmed) { stopReason = "confirm dialog did not appear or was not clickable"; performGlobalAction(GLOBAL_ACTION_BACK); return false }
        // 3. verify: the page's Force stop button turns disabled once the process is gone
        var stopped = false
        for (i in 0 until 10) {
            Thread.sleep(500)
            val now = findExact("force stop", clickableOnly = false)
            if (now != null && !now.isEnabled) { stopped = true; break }
        }
        if (!stopped) stopReason = "Force stop was confirmed but the app still looks running"
        performGlobalAction(GLOBAL_ACTION_HOME)
        return stopped
    }

    private fun allRoots(): List<AccessibilityNodeInfo> =
        windows.mapNotNull { it.root }.ifEmpty { listOfNotNull(rootInActiveWindow) }

    /** First visible node whose text or description equals [label] (case-insensitive). */
    private fun findExact(label: String, clickableOnly: Boolean, skip: AccessibilityNodeInfo? = null): AccessibilityNodeInfo? {
        for (root in allRoots()) {
            val hit = root.findAccessibilityNodeInfosByText(label).firstOrNull {
                it.isVisibleToUser && it != skip &&
                    (it.text?.toString()?.trim().equals(label, true) || it.contentDescription?.toString()?.trim().equals(label, true)) &&
                    (!clickableOnly || it.isClickable || it.parent?.isClickable == true)
            }
            if (hit != null) return hit
        }
        return null
    }

    private fun clickNode(n: AccessibilityNodeInfo): Boolean {
        var t: AccessibilityNodeInfo? = n
        while (t != null && !t.isClickable) t = t.parent
        if (t != null && t.isEnabled && t.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return true
        val r = Rect().also { n.getBoundsInScreen(it) }
        return tap(r.exactCenterX().toDouble(), r.exactCenterY().toDouble(), 50)
    }

    private fun wake() {
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        @Suppress("DEPRECATION")
        pm.newWakeLock(PowerManager.SCREEN_BRIGHT_WAKE_LOCK or PowerManager.ACQUIRE_CAUSES_WAKEUP, "stick:wake").acquire(3000)
    }

    private fun findKey(label: String): AccessibilityNodeInfo? {
        for (w in windows) {
            val root = w.root ?: continue
            val hit = root.findAccessibilityNodeInfosByText(label).firstOrNull {
                it.text?.toString() == label || it.contentDescription?.toString() == label
            }
            if (hit != null) return hit
        }
        return null
    }

    private fun press(label: String): Boolean {
        var n = findKey(label) ?: return false
        var t: AccessibilityNodeInfo? = n
        while (t != null && !t.isClickable) t = t.parent
        if (t != null && t.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return true
        val b = Rect().also { n.getBoundsInScreen(it) }
        return tap(b.exactCenterX().toDouble(), b.exactCenterY().toDouble(), 50)
    }

    /**
     * Wakes the screen, swipes the keyguard up and taps the saved PIN on the on-screen keypad.
     * Opt-in (Services > locked-phone operation). Best effort: returns false if the phone is still locked.
     * Not device-verified; PIN keypads differ by vendor.
     */
    private fun unlock(): Boolean {
        check(Prefs.flag(this, Prefs.LOCKED_OPS, false)) { "locked-phone operation is off in Stick Services" }
        val km = getSystemService(Context.KEYGUARD_SERVICE) as android.app.KeyguardManager
        if (!km.isKeyguardLocked) return true
        val pin = checkNotNull(SecureStore.get(this, "lock_pin")) { "no PIN saved in Stick settings" }
        wake()
        Thread.sleep(600)
        val m = resources.displayMetrics
        swipe(m.widthPixels / 2.0, m.heightPixels * 0.85, m.widthPixels / 2.0, m.heightPixels * 0.25, 250)
        Thread.sleep(800)
        for (d in pin) {
            if (!press(d.toString())) return false
            Thread.sleep(120)
        }
        if (km.isKeyguardLocked) { press("Enter") || press("OK"); Thread.sleep(900) }
        return !km.isKeyguardLocked
    }

    @Suppress("DEPRECATION")
    private fun keepAwake(on: Boolean) {
        if (on && awake == null) {
            val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
            awake = pm.newWakeLock(PowerManager.SCREEN_BRIGHT_WAKE_LOCK or PowerManager.ON_AFTER_RELEASE, "stick:awake")
                .also { it.acquire(60 * 60 * 1000L) }
        } else if (!on) {
            awake?.let { if (it.isHeld) it.release() }
            awake = null
        }
    }

    companion object {
        @Volatile var instance: StickAccessibilityService? = null
    }
}
