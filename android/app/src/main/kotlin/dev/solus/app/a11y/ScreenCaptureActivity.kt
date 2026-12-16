package dev.solus.app.a11y

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.media.projection.MediaProjectionManager
import android.os.Bundle

/**
 * The one thing that cannot happen behind his back: the consent prompt.
 *
 * Android will not capture the screen without a person tapping Allow, and it
 * asks once per session. This activity does nothing but put that prompt up,
 * hand the answer to [ProjectionService], and finish, so the only way a
 * session starts is a tap he made.
 */
class ScreenCaptureActivity : Activity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Projection.markAsked()
        val mgr = getSystemService(Context.MEDIA_PROJECTION_SERVICE)
            as MediaProjectionManager
        @Suppress("DEPRECATION")
        startActivityForResult(mgr.createScreenCaptureIntent(), REQ)
    }

    @Deprecated("the consent result is the whole point; no androidx here to register for it")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode != REQ) {
            super.onActivityResult(requestCode, resultCode, data)
            return
        }
        if (resultCode == RESULT_OK && data != null) {
            ProjectionService.start(this, resultCode, data)
        } else {
            Projection.markRefused()
        }
        finish()
    }

    companion object {
        private const val REQ = 7712
    }
}
