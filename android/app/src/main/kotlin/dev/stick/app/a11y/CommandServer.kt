package dev.stick.app.a11y

import android.util.Log
import dev.stick.core.Wire
import java.io.IOException
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import kotlinx.serialization.json.JsonObject

/** Loopback-only server for the phone-control line protocol (see [Wire]).
 *  [token] is read per connection so a regenerated or first-run-raced token never strands the server. */
class CommandServer(private val token: () -> String, private val handler: (String, JsonObject) -> JsonObject) {
    @Volatile private var sock: ServerSocket? = null
    @Volatile private var closed = false

    fun start() {
        Thread({ run() }, "stick-server").apply { isDaemon = true }.start()
    }

    fun stop() {
        closed = true
        try { sock?.close() } catch (_: IOException) { }
    }

    private fun run() {
        var backoff = 200L
        while (!closed) {
            try {
                // SO_REUSEADDR: after a force-stop or crash the old socket sits in TIME_WAIT and a
                // plain bind fails, which used to leave the service up but the listener dead.
                val s = ServerSocket()
                s.reuseAddress = true
                s.bind(InetSocketAddress(InetAddress.getByName("127.0.0.1"), PORT), 8)
                sock = s
                backoff = 200L
                while (!s.isClosed && !closed) {
                    val c = s.accept()
                    Thread({ serve(c) }, "stick-conn").apply { isDaemon = true }.start()
                }
            } catch (e: IOException) {
                if (closed) return
                Log.w(TAG, "command server: ${e.message}; rebinding in ${backoff}ms")
                try { sock?.close() } catch (_: IOException) { }
                sock = null
                Thread.sleep(backoff)
                backoff = (backoff * 2).coerceAtMost(5000L)
            } catch (e: Exception) {
                Log.e(TAG, "command server died", e)
                return
            }
        }
    }

    private fun serve(c: Socket) {
        try {
            c.use {
                val input = it.getInputStream().bufferedReader(Charsets.UTF_8)
                val out = it.getOutputStream().bufferedWriter(Charsets.UTF_8)
                val token = token()
                while (true) {
                    val line = input.readLine() ?: break
                    val o = Wire.handle(line, token, handler)
                    out.write(o.reply)
                    out.write("\n")
                    out.flush()
                    if (o.close) break
                }
            }
        } catch (e: Exception) {
            // Never let a bad connection take down the process (and with it the accessibility service).
            Log.w(TAG, "connection dropped: ${e.message}")
        }
    }

    companion object {
        const val PORT = 7788
        private const val TAG = "StickServer"
    }
}
