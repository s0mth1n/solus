package dev.stick.app

import android.content.Context
import android.util.Base64
import java.security.SecureRandom

/** Settings. Plain values live in app-private prefs; secrets go through [SecureStore]. */
object Prefs {
    const val DEFAULT_AGENT_URL = "http://127.0.0.1:8787"
    const val PHONE_CONTROL = "phone_control"
    const val LOCKED_OPS = "locked_ops"
    const val BACKGROUND_BROWSER = "background_browser"
    const val ONBOARDED = "onboarded"

    private fun p(c: Context) = c.getSharedPreferences("stick", Context.MODE_PRIVATE)

    fun flag(c: Context, name: String, default: Boolean): Boolean = p(c).getBoolean(name, default)
    fun setFlag(c: Context, name: String, v: Boolean) { p(c).edit().putBoolean(name, v).apply() }

    fun text(c: Context, name: String): String = p(c).getString(name, "") ?: ""
    fun setText(c: Context, name: String, v: String) { p(c).edit().putString(name, v.trim()).apply() }

    fun agentUrl(c: Context): String = p(c).getString("agent_url", DEFAULT_AGENT_URL) ?: DEFAULT_AGENT_URL
    fun agentToken(c: Context): String = SecureStore.get(c, "agent_token") ?: ""

    fun saveAgent(c: Context, url: String, token: String) {
        p(c).edit().putString("agent_url", url.trim().ifEmpty { DEFAULT_AGENT_URL }).apply()
        if (token.isNotEmpty()) SecureStore.put(c, "agent_token", token.trim())
    }

    /** Token the agent must present on the phone-control socket. Created on first use.
     *  Synchronized: the UI and the accessibility service can race on first enable, and two
     *  concurrent generations would leave the server holding a token the store overwrote. */
    @Synchronized fun phoneToken(c: Context): String {
        SecureStore.get(c, "phone_token")?.let { return it }
        val b = ByteArray(18).also { SecureRandom().nextBytes(it) }
        val t = Base64.encodeToString(b, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)
        SecureStore.put(c, "phone_token", t)
        return t
    }
}
