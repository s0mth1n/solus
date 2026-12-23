package dev.stick.app

import android.app.Application
import dev.stick.app.web.WebBridge

class StickApp : Application() {
    override fun onCreate() {
        super.onCreate()
        instance = this
        WebBridge.start(this) // headless WebView browser backend on 127.0.0.1:7789, idle until first call
        Thread { PythonHost.start(this); Session.restart(this) }.start() // brain in-process; never on the main thread
    }

    companion object { lateinit var instance: StickApp private set }
}
