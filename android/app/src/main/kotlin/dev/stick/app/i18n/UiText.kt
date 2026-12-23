package dev.stick.app.i18n

import androidx.annotation.StringRes
import dev.stick.app.StickApp

/** String lookup used by the copied Mika components. */
fun tr(@StringRes id: Int, vararg args: Any?): String = StickApp.instance.getString(id, *args)
