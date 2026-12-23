package dev.stick.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Icon
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import dev.stick.app.ui.theme.StickIcons
import dev.stick.app.ui.theme.StickSize
import dev.stick.app.ui.theme.StickTheme
import dev.stick.app.ui.theme.systemBarsFor

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            StickTheme {
                val dark = StickTheme.colors.isDark
                SideEffect { systemBarsFor(dark) }
                StickRoot()
            }
        }
    }

    override fun onStart() {
        super.onStart()
        Session.start(this)
    }
}

private data class Tab(val name: String, val icon: ImageVector)

private val tabs = listOf(
    Tab("Chat", StickIcons.Message),
    Tab("Services", StickIcons.ListChecks),
    Tab("Settings", StickIcons.Gear),
)

@Composable
private fun StickRoot() {
    val ctx = LocalContext.current
    val c = StickTheme.colors
    var tab by remember { mutableIntStateOf(0) }
    var onboarded by remember { mutableStateOf(Prefs.flag(ctx, Prefs.ONBOARDED, false)) }
    if (!onboarded) {
        Onboarding { Prefs.setFlag(ctx, Prefs.ONBOARDED, true); onboarded = true }
        return
    }
    Scaffold(
        containerColor = c.bg,
        bottomBar = {
            NavigationBar(containerColor = c.surface, tonalElevation = 0.dp) {
                tabs.forEachIndexed { i, t ->
                    NavigationBarItem(
                        selected = tab == i,
                        onClick = { tab = i },
                        icon = { Icon(t.icon, t.name, Modifier.size(StickSize.Icon)) },
                        label = { Text(t.name) },
                        colors = NavigationBarItemDefaults.colors(
                            selectedIconColor = c.accent,
                            selectedTextColor = c.ink,
                            unselectedIconColor = c.ink3,
                            unselectedTextColor = c.ink3,
                            indicatorColor = c.accentSoft,
                        ),
                    )
                }
            }
        },
    ) { pad ->
        Box(Modifier.fillMaxSize().padding(pad)) {
            when (tab) {
                0 -> ChatScreen()
                1 -> ServicesScreen()
                else -> SettingsScreen()
            }
        }
    }
}
