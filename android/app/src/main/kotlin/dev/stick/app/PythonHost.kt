package dev.stick.app

import android.content.Context
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import org.json.JSONArray
import org.json.JSONObject

/** Hosts the Stick brain (the repo's backend/stick Python package) in-process through Chaquopy. */
object PythonHost {
    @Volatile var status: String = "not started"
        private set

    @Volatile var running: Boolean = false
        private set

    private class Spec(val env: String, val name: String, val url: String, val model: String, val rpm: Int, val account: String = "")

    /** Provider chain, tried in order: OpenRouter (Tinsel Alpha), then the NVIDIA accounts, then Gemini and Groq. */
    private val keys = listOf(
        Spec("OPENROUTER_API_KEY", "openrouter-tinsel", "https://openrouter.ai/api/v1", "stealth/tinsel-alpha", 0),
        Spec("NVIDIA_API_KEY", "nim-main", "https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3.5-lightning-30b-a3b", 35, "nim-personal"),
        Spec("NVIDIA_API_KEY_2", "nim-second", "https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3.5-lightning-30b-a3b", 35, "nim-second"),
        Spec("GEMINI_API_KEY", "gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-flash", 10),
        Spec("GROQ_API_KEY", "groq-main", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", 28),
    )

    fun dataDir(ctx: Context): File = File(ctx.filesDir, "stick").also { it.mkdirs() }

    /** The agent's own bearer token for the app interface; created by the agent on first run. */
    fun appToken(ctx: Context): String =
        try { File(dataDir(ctx), "app_token").readText().trim() } catch (_: Exception) { "" }

    private fun config(ctx: Context): JSONObject? {
        val env = JSONObject()
        val providers = JSONArray()
        for (k in keys) {
            val v = SecureStore.get(ctx, "key:${k.env}") ?: continue
            env.put(k.env, v)
            providers.put(JSONObject().apply {
                put("name", k.name); put("base_url", k.url); put("api_key_env", k.env)
                put("model", k.model); put("rpm", k.rpm); put("max_tokens", 4096)
                if (k.account.isNotEmpty()) put("account", k.account)
            })
        }
        if (providers.length() == 0) { status = "Add an API key in Settings"; return null }
        // Telegram is optional: only wire it when both the bot token and the user id are saved.
        val tgToken = SecureStore.get(ctx, "key:TELEGRAM_BOT_TOKEN")
        val uid = Prefs.text(ctx, "tg_user")
        val withTelegram = !tgToken.isNullOrEmpty() && uid.isNotEmpty()
        if (withTelegram) env.put("SOLUS_TG_TOKEN", tgToken)
        return JSONObject().apply {
            put("env", env)
            // Telegram is master-switched by telegram.enabled in the agent core (default off).
            // The app must NOT write a telegram block that turns polling on; a pairing flow
            // (feat/telegram-pairing on core) replaces this. Saved token/user id stay in the
            // vault/prefs for that flow.
            put("providers", providers)
            put("paths", JSONObject().put("data", dataDir(ctx).absolutePath))
            put("services", JSONObject().apply {
                put("app_api", true); put("app_port", 8787)
                put("phone", Prefs.flag(ctx, Prefs.PHONE_CONTROL, true))
                // Background browsing: on by default. The in-app WebView bridge serves browser
                // tools on 127.0.0.1:7789 (same wire shape and token as the phone socket).
                put("browser", Prefs.flag(ctx, Prefs.BACKGROUND_BROWSER, true)); put("shell", false)
                put("browser_bridge", "127.0.0.1:${dev.stick.app.web.WebBridge.PORT}")
            })
        }
    }

    /** Starts the interpreter and the agent. Safe to call again; runs off the main thread. */
    @Synchronized fun start(ctx: Context): String {
        if (running) return status
        status = try {
            if (!Python.isStarted()) Python.start(AndroidPlatform(ctx.applicationContext))
            val cfg = config(ctx) ?: return status
            // The agent reads the phone-control token from <data>/arc_token (private app storage).
            File(dataDir(ctx), "arc_token").writeText(Prefs.phoneToken(ctx))
            val cfgFile = File(dataDir(ctx), "config.json").also { it.writeText(cfg.toString()) }
            val res = Python.getInstance().getModule("stick.embed").callAttr("start", cfgFile.absolutePath)
            val err = res.callAttr("get", "error").toString()
            val up = res.callAttr("get", "running").toBoolean()
            running = up
            if (up) "running" else "failed: " + err.ifEmpty { "agent exited" }
        } catch (e: Exception) {
            "failed: ${e.message ?: e.javaClass.simpleName}"
        }
        return status
    }

    @Synchronized fun stop(): String {
        if (!Python.isStarted()) return status
        try { Python.getInstance().getModule("stick.embed").callAttr("stop") } catch (_: Exception) { }
        running = false
        status = "stopped"
        return status
    }
}
