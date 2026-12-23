// Adapted from Mika (https://github.com/wangzan101/mika, Apache-2.0, a8133a0). Modified for Stick: renamed Mika to Stick.
// See ../../NOTICE.
package dev.stick.app.ui

/** In-app link opener hook, installed by whoever can show web content; null opens externally. */
internal object InAppLinks {
    @Volatile var open: ((String) -> Boolean)? = null
}
