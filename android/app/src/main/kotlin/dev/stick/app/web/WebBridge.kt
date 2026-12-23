package dev.stick.app.web

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.os.Handler
import android.os.Looper
import android.util.Base64
import android.webkit.WebView
import android.webkit.WebViewClient
import dev.stick.app.Prefs
import dev.stick.core.Wire
import java.io.ByteArrayOutputStream
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive

/**
 * The in-app browser backend: a headless WebView driven over a loopback JSON-lines socket,
 * the same wire shape as the phone-control socket ({"token","id","method","params"}), same token
 * (Prefs.phoneToken, which the agent reads from <data>/arc_token). The Python browser tools talk
 * to this when services.browser is on and no CDP backend exists.
 *
 * Methods: open {url, timeout_ms?} -> {final_url, title, text, timed_out}
     *          (a main-frame load error replies ok:false with "load failed: ...")
 *          click {selector} or {text} -> {clicked: true|false} (a miss is not an error)
 *          type {selector, text} -> {typed}
 *          screenshot {} -> {png_base64, width, height}
 *          eval {js} -> {value}
 *          wait {ms} -> {waited}
 */
object WebBridge {
    const val PORT = 7789
    private const val VIEW_W = 1080
    private const val VIEW_H = 1920
    private const val DESKTOP_UA =
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

    @Volatile private var sock: ServerSocket? = null
    @Volatile private var closed = false
    @Volatile private var started = false
    private var webView: WebView? = null // main thread only

    @Synchronized fun start(ctx: Context) {
        if (started) return
        started = true
        val app = ctx.applicationContext
        Thread({ run(app) }, "stick-webbridge").apply { isDaemon = true }.start()
    }

    private fun run(ctx: Context) {
        var backoff = 200L
        while (!closed) {
            try {
                val s = ServerSocket()
                s.reuseAddress = true
                s.bind(InetSocketAddress(InetAddress.getByName("127.0.0.1"), PORT), 8)
                sock = s
                backoff = 200L
                while (!s.isClosed && !closed) {
                    val c = s.accept()
                    Thread({ serve(ctx, c) }, "stick-web-conn").apply { isDaemon = true }.start()
                }
            } catch (e: Exception) {
                if (closed) return
                try { sock?.close() } catch (_: Exception) { }
                sock = null
                Thread.sleep(backoff)
                backoff = (backoff * 2).coerceAtMost(5000L)
            }
        }
    }

    private fun serve(ctx: Context, c: java.net.Socket) {
        try {
            c.use {
                val input = it.getInputStream().bufferedReader(Charsets.UTF_8)
                val out = it.getOutputStream().bufferedWriter(Charsets.UTF_8)
                while (true) {
                    val line = input.readLine() ?: break
                    if (line.isBlank()) continue
                    val outcome = Wire.handle(line, Prefs.phoneToken(ctx)) { m, p -> dispatch(ctx, m, p) }
                    out.write(outcome.reply); out.newLine(); out.flush()
                    if (outcome.close) break
                }
            }
        } catch (_: Exception) { }
    }

    private fun dispatch(ctx: Context, method: String, p: JsonObject): JsonObject = when (method) {
        "open" -> {
            val url = p["url"]?.jsonPrimitive?.contentOrNull ?: throw IllegalArgumentException("url required")
            val timeout = p["timeout_ms"]?.jsonPrimitive?.contentOrNull?.toLongOrNull() ?: 30_000L
            open(ctx, url, timeout)
        }
        "click" -> click(ctx, p["selector"]?.jsonPrimitive?.contentOrNull, p["text"]?.jsonPrimitive?.contentOrNull)
        "type" -> type(
            ctx,
            p["selector"]?.jsonPrimitive?.contentOrNull ?: throw IllegalArgumentException("selector required"),
            p["text"]?.jsonPrimitive?.contentOrNull ?: "",
        )
        "screenshot" -> screenshot(ctx)
        "eval" -> {
            val js = p["js"]?.jsonPrimitive?.contentOrNull ?: throw IllegalArgumentException("js required")
            buildJsonObject { put("value", JsonPrimitive(evalJs(ctx, js))) }
        }
        "wait" -> {
            val ms = (p["ms"]?.jsonPrimitive?.contentOrNull?.toLongOrNull() ?: 1000L).coerceIn(0, 30_000L)
            Thread.sleep(ms)
            buildJsonObject { put("waited", JsonPrimitive(ms)) }
        }
        else -> throw IllegalArgumentException("unknown method: $method")
    }

    private fun <T> onMain(block: () -> T): T {
        if (Looper.myLooper() == Looper.getMainLooper()) return block()
        val latch = CountDownLatch(1)
        var result: Result<T>? = null
        Handler(Looper.getMainLooper()).post {
            result = try { Result.success(block()) } catch (e: Throwable) { Result.failure(e) }
            latch.countDown()
        }
        latch.await(60, TimeUnit.SECONDS)
        return result!!.getOrThrow()
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun webView(ctx: Context): WebView = webView ?: WebView(ctx.applicationContext).also { w ->
        w.settings.javaScriptEnabled = true
        w.settings.domStorageEnabled = true
        w.settings.userAgentString = DESKTOP_UA
        android.webkit.CookieManager.getInstance().setAcceptCookie(true)
        w.layout(0, 0, VIEW_W, VIEW_H)
        webView = w
    }

    /**
     * evaluateJavascript delivers its result on the main looper, so never block the main thread
     * waiting for it. This posts the call and blocks the calling (socket) thread instead.
     */
    private fun evalJs(ctx: Context, js: String): String {
        val latch = CountDownLatch(1)
        var v = ""
        onMain {
            webView(ctx).evaluateJavascript(js) { r ->
                v = when {
                    r == null || r == "null" -> ""
                    r.startsWith("\"") -> try { Json.parseToJsonElement(r).jsonPrimitive.content } catch (_: Exception) { r }
                    else -> r
                }
                latch.countDown()
            }
        }
        latch.await(20, TimeUnit.SECONDS)
        return v
    }

    /**
     * open() only browses the public web: refuse non-http(s) schemes (file:, content:, intent: ...)
     * and loopback/private hosts, both for the requested URL and again for the final URL after
     * redirects. Runs on the socket thread (DNS resolution is not allowed on the main thread).
     */
    private fun checkPublicUrl(url: String): String {
        val u = try { java.net.URI(url) } catch (e: Exception) { throw IllegalArgumentException("bad url") }
        val scheme = u.scheme?.lowercase() ?: throw IllegalArgumentException("url has no scheme")
        if (scheme != "http" && scheme != "https") throw IllegalArgumentException("scheme not allowed: $scheme")
        val host = u.host ?: throw IllegalArgumentException("url has no host")
        if (host.equals("localhost", true) || host.endsWith(".localhost", true) || host.endsWith(".local", true) || host.endsWith(".internal", true))
            throw IllegalArgumentException("loopback host not allowed")
        val addr = try { InetAddress.getByName(host) } catch (e: Exception) { throw IllegalArgumentException("host does not resolve: $host") }
        if (addr.isLoopbackAddress || addr.isAnyLocalAddress || addr.isSiteLocalAddress || addr.isLinkLocalAddress || addr.isMulticastAddress)
            throw IllegalArgumentException("private or loopback host not allowed")
        return url
    }

    private fun open(ctx: Context, url: String, timeoutMs: Long): JsonObject {
        checkPublicUrl(url)
        val latch = CountDownLatch(1)
        val loadError = arrayOfNulls<String>(1)
        onMain {
            val w = webView(ctx)
            w.webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView, u: String) { latch.countDown() }
                override fun onReceivedError(view: WebView, request: android.webkit.WebResourceRequest, error: android.webkit.WebResourceError) {
                    // Main-frame failures (ERR_CLEARTEXT_NOT_PERMITTED, DNS, ...) must reach the agent.
                    if (request.isForMainFrame) { loadError[0] = error.description?.toString(); latch.countDown() }
                }
            }
            w.loadUrl(url)
        }
        val finished = latch.await(timeoutMs.coerceIn(1000, 120_000), TimeUnit.MILLISECONDS)
        val finalUrl = onMain { webView(ctx).url ?: url }
        loadError[0]?.let { throw IllegalStateException("load failed: $it ($finalUrl)") }
        try {
            checkPublicUrl(finalUrl)
        } catch (e: IllegalArgumentException) {
            // A redirect landed somewhere refused: leave the page and say so.
            onMain { webView(ctx).loadUrl("about:blank") }
            throw IllegalArgumentException("redirect to a refused URL: ${e.message}")
        }
        val title = evalJs(ctx, "document.title || ''")
        val text = evalJs(ctx, "(document.body && document.body.innerText) || ''")
        return buildJsonObject {
            put("final_url", JsonPrimitive(finalUrl))
            put("title", JsonPrimitive(title))
            put("text", JsonPrimitive(text))
            put("timed_out", JsonPrimitive(!finished))
        }
    }

    private fun click(ctx: Context, selector: String?, text: String?): JsonObject {
        val js = when {
            selector != null ->
                "(function(){var el=null;try{el=document.querySelector(${JsonPrimitive(selector)})}catch(x){return ''}if(!el)return '';el.scrollIntoView({block:'center'});el.click();return 'selector';})()"
            text != null -> "var T=${JsonPrimitive(text)};(function(){" + CLICK_TEXT_JS + "})()"
            else -> throw IllegalArgumentException("selector or text required")
        }
        val how = evalJs(ctx, js)
        // A miss is a normal answer, not an error: the agent re-reads the page with browser_state
        // (a stale element number means the page changed) and tries again.
        return buildJsonObject { put("clicked", JsonPrimitive(how.isNotEmpty())) }
    }

    /**
     * Click-by-text: normalize both sides (lowercase, collapse whitespace, strip arrows and
     * punctuation so "← Previous" matches "Previous"), exact match before partial, over links,
     * buttons, submit/button inputs, button-ish roles, labels (click forwards to the control),
     * summary and onclick elements, matching innerText, value, aria-label, title and the alt text
     * of an inner image. The smallest visible match wins. Returns 'text' or ''.
     */
    private const val CLICK_TEXT_JS = """var norm=function(s){return (s||'').toLowerCase().replace(/[\u2190-\u21FF\u00D7\u00AB\u00BB\u2039\u203A\u2022\u25B8\u25C2\u2032\u2033\u2713\u2715\u2018\u2019\u201C\u201D\u2000-\u206F\u2E00-\u2E7F]/g,' ').replace(/[.,;:!?_()*#@~\u0060{}\[\]<>\/\\|=+^%${'$'}"'-]/g,' ').replace(/\s+/g,' ').trim()};
var vis=function(e){try{var r=e.getBoundingClientRect();return r.width>0&&r.height>0;}catch(x){return true}};
var texts=function(e){var out=[];var push=function(s){s=(s||'').trim();if(s)out.push(s)};push(e.innerText||e.textContent);push(e.value);push(e.getAttribute&&e.getAttribute('aria-label'));push(e.getAttribute&&e.getAttribute('title'));var img=e.querySelector?e.querySelector('img[alt]'):null;if(img)push(img.getAttribute('alt'));return out};
var t=norm(T);
if(!t)return '';
var els=document.querySelectorAll('a,button,input[type=submit],input[type=button],[role=button],[role=link],[role=radio],[role=checkbox],[role=tab],[role=menuitem],label,summary,[onclick]');
var exact=[],partial=[];
for(var i=0;i<els.length;i++){var e=els[i];if(!vis(e))continue;var ts=texts(e),j,hitE=false,hitP=false;for(j=0;j<ts.length;j++){var n=norm(ts[j]);if(!n)continue;if(n===t){hitE=true;break}if(n.indexOf(t)>=0){hitP=true;break}}if(hitE)exact.push(e);else if(hitP)partial.push(e);}
var pool=exact.length?exact:partial;
if(!pool.length)return '';
pool.sort(function(a,b){var ra=a.getBoundingClientRect(),rb=b.getBoundingClientRect();return (ra.width*ra.height)-(rb.width*rb.height)});
var el=pool[0];
var c=(el.tagName==='LABEL')?(el.control||el.querySelector('input')||el):el;
c.scrollIntoView({block:'center'});
c.click();
return 'text';
"""

    private fun type(ctx: Context, selector: String, text: String): JsonObject {
        val js =
            "(function(){var el=document.querySelector(${JsonPrimitive(selector)});if(!el)return '';" +
                "el.focus();el.value=${JsonPrimitive(text)};" +
                "el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}));return 'ok';})()"
        val r = evalJs(ctx, js)
        if (r.isEmpty()) throw IllegalStateException("no element matched: $selector")
        return buildJsonObject { put("typed", JsonPrimitive(text.length)) }
    }

    private fun screenshot(ctx: Context): JsonObject = onMain {
        val w = webView(ctx)
        val height = (w.contentHeight * w.scale).toInt().coerceIn(1, 4096)
        w.measure(
            android.view.View.MeasureSpec.makeMeasureSpec(VIEW_W, android.view.View.MeasureSpec.EXACTLY),
            android.view.View.MeasureSpec.makeMeasureSpec(height, android.view.View.MeasureSpec.EXACTLY),
        )
        w.layout(0, 0, VIEW_W, height)
        val bmp = Bitmap.createBitmap(VIEW_W, height, Bitmap.Config.ARGB_8888)
        w.draw(Canvas(bmp))
        val baos = ByteArrayOutputStream()
        bmp.compress(Bitmap.CompressFormat.PNG, 100, baos)
        buildJsonObject {
            put("png_base64", JsonPrimitive(Base64.encodeToString(baos.toByteArray(), Base64.NO_WRAP)))
            put("width", JsonPrimitive(VIEW_W))
            put("height", JsonPrimitive(height))
        }
    }
}
