package dev.stick.app.ui.theme

import androidx.compose.runtime.Composable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.unit.IntSize

// Stick has no background-image skins (Mika's skin feature was left out). These stand-ins keep
// the copied Surfaces code unchanged: the backdrop is always absent.
class SkinBackdrop {
    var pageOrigin: Offset = Offset.Zero
    var pageSize: IntSize = IntSize.Zero
    fun draw(scope: DrawScope, origin: Offset) = Unit
}

val LocalSkinBackdrop = staticCompositionLocalOf<SkinBackdrop?> { null }

@Composable
fun rememberSkinBackdrop(): SkinBackdrop? = null
