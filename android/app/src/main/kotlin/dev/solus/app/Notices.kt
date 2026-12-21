package dev.solus.app

import android.content.Context
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import dev.solus.app.ui.components.GroupLabel
import dev.solus.app.ui.components.PageBackground
import dev.solus.app.ui.components.TopBar
import dev.solus.app.ui.theme.SolusIcons
import dev.solus.app.ui.theme.SolusSpace
import dev.solus.app.ui.theme.SolusTheme
import dev.solus.app.ui.theme.SolusType

/**
 * The third-party notices the app has to carry on the device, not only in the repo.
 *
 * FreeType's FTL (§2) requires, for redistribution in binary form, "a disclaimer
 * that states that the software is based in part of the work of the FreeType Team,
 * in the distribution documentation". An APK is the distribution here, so the notice
 * has to be reachable from inside it: `assets/licenses/NOTICES.txt` says what is
 * bundled and carries the disclaimer sentence, and `assets/licenses/FTL.TXT` is the
 * licence text the wheel's .dist-info also ships.
 */
@Composable
fun NoticesScreen(onBack: () -> Unit) {
    val ctx = LocalContext.current
    val c = SolusTheme.colors
    val notices = remember { assetText(ctx, "licenses/NOTICES.txt") }
    val licence = remember { assetText(ctx, "licenses/FTL.TXT") }
    PageBackground {
        Column(Modifier.fillMaxSize()) {
            TopBar("Notices", left = SolusIcons.Back, onLeft = onBack, leftLabel = "Back")
            Column(
                Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState())
                    .padding(horizontal = SolusSpace.Page),
            ) {
                Spacer(Modifier.height(SolusSpace.S8))
                // Selectable: the notice is worth being able to copy off the phone.
                SelectionContainer {
                    Text(notices.trim(), style = SolusType.Caption, color = c.ink2)
                }
                Spacer(Modifier.height(SolusSpace.S16))
                GroupLabel("FreeType License (FTL)")
                SelectionContainer {
                    Text(licence.trim(), style = SolusType.Micro, color = c.ink3)
                }
                Spacer(Modifier.height(SolusSpace.S24))
            }
        }
    }
}

/** The asset's text, or empty when the asset is missing (a build that lost it still opens). */
private fun assetText(ctx: Context, name: String): String =
    runCatching { ctx.assets.open(name).bufferedReader().use { it.readText() } }.getOrDefault("")
