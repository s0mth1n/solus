package dev.solus.app

import android.content.Intent
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isAltPressed
import androidx.compose.ui.input.key.isShiftPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import dev.solus.app.a11y.CommandServer
import dev.solus.app.a11y.Doze
import dev.solus.app.a11y.SolusAccessibilityService
import dev.solus.app.ui.components.BarIconButton
import dev.solus.app.ui.components.ButtonKind
import dev.solus.app.ui.components.ButtonSize
import dev.solus.app.ui.components.FooterNote
import dev.solus.app.ui.components.GroupCard
import dev.solus.app.ui.components.GroupLabel
import dev.solus.app.ui.components.InputRow
import dev.solus.app.ui.components.ListRow
import dev.solus.app.ui.components.PageBackground
import dev.solus.app.ui.components.PillTone
import dev.solus.app.ui.components.RowValue
import dev.solus.app.ui.components.SolusButton
import dev.solus.app.ui.components.SolusSwitch
import dev.solus.app.ui.components.SolusTextField
import dev.solus.app.ui.components.StatusPill
import dev.solus.app.ui.components.TopBar
import dev.solus.app.ui.components.ValueTone
import dev.solus.app.ui.components.pageBackground
import dev.solus.app.ui.theme.SolusIcons
import dev.solus.app.ui.theme.SolusShapes
import dev.solus.app.ui.theme.SolusSpace
import dev.solus.app.ui.theme.SolusTheme
import dev.solus.app.ui.theme.SolusType
import dev.solus.core.DozeExemption

@Composable
fun ChatScreen() {
    val c = SolusTheme.colors
    var draft by remember { mutableStateOf("") }
    val list = rememberLazyListState()
    val items = Session.items
    // Follow the draft as it grows (re-keyed every ~160 chars), not just when it appears (12-19).
    val live = Session.working || Session.draft.isNotEmpty()
    LaunchedEffect(items.size, live, Session.draft.length / 160) { if (items.isNotEmpty()) list.animateScrollToItem(items.lastIndex + if (live) 1 else 0) }
    PageBackground {
        Column(Modifier.fillMaxSize()) {
            TopBar("Solus", subtitle = if (Session.paused) "${Session.status} · automatic work paused" else Session.status)
            for (a in Session.approvals) {
                GroupCard(Modifier.padding(horizontal = SolusSpace.Page)) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(SolusSpace.S8)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text("Approval needed", Modifier.weight(1f), style = SolusType.BodyStrong, color = c.ink)
                            StatusPill(a.risk, tone = PillTone.Warn)
                        }
                        if (a.summary.isNotEmpty()) Text(a.summary, style = SolusType.Caption, color = c.ink2)
                        Row(horizontalArrangement = Arrangement.spacedBy(SolusSpace.S8)) {
                            SolusButton("Approve", { Session.decide(a, true) }, Modifier.weight(1f), size = ButtonSize.Medium)
                            SolusButton("Deny", { Session.decide(a, false) }, Modifier.weight(1f), kind = ButtonKind.Secondary, size = ButtonSize.Medium)
                        }
                    }
                }
            }
            LazyColumn(
                state = list,
                modifier = Modifier.weight(1f).fillMaxWidth(),
                contentPadding = PaddingValues(horizontal = SolusSpace.Page, vertical = SolusSpace.S8),
                verticalArrangement = Arrangement.spacedBy(SolusSpace.S8),
            ) {
                if (items.isEmpty()) {
                    item("empty") { ChatEmptyState(onPick = { Session.send(it) }) }
                }
                items(items, key = { it.id }) { m -> ChatBubble(m) }
                // The reply as it is written replaces the pulse once the first delta lands (12-19).
                if (Session.draft.isNotEmpty()) {
                    item("draft") { DraftBubble(Session.draft) }
                } else if (Session.working) {
                    item("working") { WorkingBubble() }
                }
            }
            Row(
                Modifier.fillMaxWidth().pageBackground(c.bg).imePadding()
                    .padding(start = SolusSpace.Page, end = SolusSpace.S8, top = SolusSpace.S8, bottom = SolusSpace.S8),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                SolusTextField(
                    draft, { draft = it },
                    Modifier.weight(1f).heightIn(min = 48.dp, max = 132.dp)
                        .onPreviewKeyEvent { ev ->
                            // Hardware Enter sends; Shift+Enter or Alt+Enter inserts a newline.
                            if (ev.type == KeyEventType.KeyDown &&
                                (ev.key == Key.Enter || ev.key == Key.NumPadEnter)
                            ) {
                                if (ev.isShiftPressed || ev.isAltPressed) {
                                    draft += "\n"
                                } else {
                                    val t = draft.trim()
                                    if (t.isNotEmpty()) { Session.send(t); draft = "" }
                                }
                                true
                            } else false
                        },
                    placeholder = { Text("Message") }, maxLines = 4,
                    keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(imeAction = androidx.compose.ui.text.input.ImeAction.Send),
                    keyboardActions = androidx.compose.foundation.text.KeyboardActions(onSend = {
                        val t = draft.trim()
                        if (t.isNotEmpty()) { Session.send(t); draft = "" }
                    }),
                )
                Spacer(Modifier.width(SolusSpace.S4))
                BarIconButton(SolusIcons.Up, "Send", onClick = {
                    val t = draft.trim()
                    if (t.isNotEmpty()) { Session.send(t); draft = "" }
                })
            }
        }
    }
}

@Composable
private fun ChatBubble(m: ChatItem) {
    val c = SolusTheme.colors
    if (m.who == "You") {
        // User: right-aligned bubble, faint accent over the page, tail at the bottom right (Mika's user bubble).
        // The agent's reaction is on the owner's message, so its chip sits under this bubble (12-19).
        Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.End) {
            Box(
                Modifier.widthIn(max = 320.dp)
                    .background(c.userBubble, SolusShapes.UserBubble),
            ) {
                SelectionContainer {
                    Text(m.text, Modifier.padding(horizontal = 13.dp, vertical = 9.dp), style = SolusType.Body, color = c.ink)
                }
            }
            if (m.react != null) {
                Box(
                    Modifier.padding(end = 10.dp, top = 2.dp)
                        .background(c.fill, androidx.compose.foundation.shape.RoundedCornerShape(50))
                        .padding(horizontal = 7.dp, vertical = 1.dp),
                ) {
                    Text(m.react, style = SolusType.Caption, color = c.ink2)
                }
            }
        }
    } else {
        // Agent: left-aligned answer bubble (Mika's AnswerBubble: full rounding, tail bottom left),
        // markdown-rendered like Mika's answers, with the react as a small emoji chip underneath.
        Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.Start) {
            Box(
                Modifier.widthIn(max = 320.dp)
                    .background(c.answer, SolusShapes.AnswerBubble),
            ) {
                dev.solus.app.ui.MarkdownText(m.text, SolusType.Body, Modifier.padding(horizontal = 13.dp, vertical = 9.dp))
            }
            if (m.react != null) {
                Box(
                    Modifier.padding(start = 10.dp, top = 2.dp)
                        .background(c.fill, androidx.compose.foundation.shape.RoundedCornerShape(50))
                        .padding(horizontal = 7.dp, vertical = 1.dp),
                ) {
                    Text(m.react, style = SolusType.Caption, color = c.ink2)
                }
            }
        }
    }
}

@Composable
private fun ChatEmptyState(onPick: (String) -> Unit) {
    val c = SolusTheme.colors
    Column(
        Modifier.fillMaxWidth().padding(top = 96.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(SolusSpace.S8),
    ) {
        Text("Ask Solus anything", style = SolusType.Title, color = c.ink)
        Text("It can chat, read the screen, open web pages and run the services you turn on.", style = SolusType.Caption, color = c.ink3)
        Spacer(Modifier.height(SolusSpace.S8))
        listOf(
            "What's on my screen?",
            "Open https://example.com and summarize it",
            "What can you do on this phone?",
        ).forEach { idea ->
            SolusButton(idea, { onPick(idea) }, kind = ButtonKind.Tonal, size = ButtonSize.Medium)
        }
    }
}

@Composable
private fun DraftBubble(text: String) {
    val c = SolusTheme.colors
    // The answer bubble's look, rendered with the streaming preview (half-written markdown closed for
    // display only). The final "reply" event replaces it with the authoritative text (12-19).
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.Start) {
        Box(Modifier.widthIn(max = 320.dp).background(c.answer, SolusShapes.AnswerBubble)) {
            dev.solus.app.ui.MarkdownText(text, SolusType.Body, Modifier.padding(horizontal = 13.dp, vertical = 9.dp), streaming = true)
        }
    }
}

@Composable
private fun WorkingBubble() {
    val c = SolusTheme.colors
    // The pulse until the first delta of the reply lands; DraftBubble takes over from there (12-19).
    val dots = listOf(".", "..", "...")
    var i by remember { mutableIntStateOf(0) }
    LaunchedEffect(Unit) { while (true) { kotlinx.coroutines.delay(450); i = (i + 1) % 3 } }
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.Start) {
        Box(Modifier.background(c.answer, SolusShapes.AnswerBubble)) {
            Text("working" + dots[i], Modifier.padding(horizontal = 13.dp, vertical = 9.dp), style = SolusType.Body, color = c.ink3)
        }
    }
}

@Composable
fun ServicesScreen() {
    val ctx = LocalContext.current
    val c = SolusTheme.colors
    var tick by remember { mutableIntStateOf(0) }
    var phone by remember { mutableStateOf(Prefs.flag(ctx, Prefs.PHONE_CONTROL, true)) }
    var locked by remember { mutableStateOf(Prefs.flag(ctx, Prefs.LOCKED_OPS, false)) }
    var browser by remember { mutableStateOf(Prefs.flag(ctx, Prefs.BACKGROUND_BROWSER, true)) }
    var pin by remember { mutableStateOf("") }
    var pinNote by remember { mutableStateOf(if (SecureStore.has(ctx, "lock_pin")) "PIN saved." else "No PIN saved.") }
    val running = tick >= 0 && SolusAccessibilityService.instance != null
    // B18/B19 (12-19): read the device-idle whitelist from the OS on every recompose and every
    // tick, never remembered: a true kept from an earlier read is how B19 lied.
    val doze = if (tick >= 0) Doze.state(ctx) else DozeExemption.State.UNKNOWN
    var dozeNote by remember { mutableStateOf("") }
    // Coming back from the system dialog or settings list re-reads the state.
    val dozeAsk = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { tick++ }
    PageBackground {
        Column(Modifier.fillMaxSize()) {
            TopBar("Services")
            Column(
                Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState())
                    .padding(horizontal = SolusSpace.Page),
            ) {
                Spacer(Modifier.height(SolusSpace.S4))
                GroupLabel("Phone control")
                GroupCard {
                    ListRow(
                        SolusIcons.Phone, "Phone control",
                        subtitle = "Lets the agent read the screen, tap, swipe, type and open apps.",
                        first = true,
                        trailing = { SolusSwitch(phone, { phone = it; Prefs.setFlag(ctx, Prefs.PHONE_CONTROL, it) }) },
                    )
                    ListRow(
                        SolusIcons.Check, "Accessibility service",
                        subtitle = if (running) "Solus phone control service is running." else "Turn on the Solus service in Android settings.",
                        trailing = { RowValue(if (running) "Running" else "Off", tone = if (running) ValueTone.Ok else ValueTone.Warn) },
                    )
                    ListRow(SolusIcons.Terminal, "Command socket", trailing = { RowValue("127.0.0.1:${CommandServer.PORT}") })
                    Box(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp)) {
                        // The only place this token is readable: the prefs file holds it Keystore-encrypted.
                        SelectionContainer {
                            Text("Phone token: ${Prefs.phoneToken(ctx)}", style = SolusType.Caption, color = c.ink2)
                        }
                    }
                    ListRow(
                        SolusIcons.Spark, "Background browsing",
                        subtitle = "Browser tools for the agent. Needs a Chromium CDP backend on the device; without one the tools say so instead of failing.",
                        trailing = {
                            SolusSwitch(browser, {
                                browser = it
                                Prefs.setFlag(ctx, Prefs.BACKGROUND_BROWSER, it)
                                restartAgent(ctx) { }
                            })
                        },
                    )
                    ListRow(
                        SolusIcons.Spark, "Solus agent",
                        subtitle = PythonHost.status,
                        trailing = { RowValue(if (PythonHost.running) "On" else "Off", tone = if (PythonHost.running) ValueTone.Ok else ValueTone.Plain) },
                    )
                    ListRow(
                        SolusIcons.Leaf, "Battery optimisation",
                        subtitle = dozeNote.ifEmpty { DozeExemption.detail(doze) },
                        trailing = {
                            RowValue(
                                DozeExemption.label(doze),
                                tone = if (doze == DozeExemption.State.EXEMPT) ValueTone.Ok else ValueTone.Warn,
                            )
                        },
                    )
                    if (DozeExemption.offerRequest(doze)) {
                        Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = SolusSpace.S8)) {
                            // Only on the owner's tap: the system dialog is theirs to answer, never raised on its own.
                            SolusButton(
                                "Allow in background",
                                {
                                    dozeNote = if (Doze.open(ctx) { dozeAsk.launch(it) }) ""
                                    else "This phone has no battery optimisation screen. Set Solus to Unrestricted in its App info."
                                },
                                Modifier.fillMaxWidth(), kind = ButtonKind.Tonal, size = ButtonSize.Small,
                            )
                        }
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(SolusSpace.S8)) {
                    SolusButton(
                        "Accessibility settings",
                        { ctx.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) },
                        Modifier.weight(1f), kind = ButtonKind.Tonal, size = ButtonSize.Medium,
                    )
                    SolusButton("Refresh", { tick++ }, Modifier.weight(1f), kind = ButtonKind.Secondary, size = ButtonSize.Medium)
                }
                Spacer(Modifier.height(SolusSpace.S8))
                SolusButton(
                    "Restart agent",
                    { Thread { PythonHost.stop(); PythonHost.start(ctx); Session.restart(ctx); tick++ }.start() },
                    Modifier.fillMaxWidth(), kind = ButtonKind.Tonal, size = ButtonSize.Medium,
                )
                Spacer(Modifier.height(SolusSpace.S20))
                GroupLabel("Phone token")
                GroupCard(note = "Give this token to the agent only. Anyone holding it can drive this phone.") {
                    SelectionContainer {
                        Text(Prefs.phoneToken(ctx), Modifier.fillMaxWidth().padding(16.dp), style = SolusType.Caption, color = c.ink2)
                    }
                }
                Spacer(Modifier.height(SolusSpace.S8))
                GroupLabel("Locked phone")
                GroupCard(
                    note = "Off by default. Uses more battery and resources. When on, Solus wakes the screen and types " +
                        "your lock PIN to unlock the phone, then locks it again. The PIN is stored encrypted on this " +
                        "phone (Android Keystore) and used only for this. Anyone who can control Solus can then unlock " +
                        "your phone.",
                ) {
                    ListRow(
                        SolusIcons.Moon, "Work while the phone is locked",
                        subtitle = "Tasks that need an unlock say so when this is off.",
                        first = true,
                        trailing = { SolusSwitch(locked, { locked = it; Prefs.setFlag(ctx, Prefs.LOCKED_OPS, it) }) },
                    )
                    if (locked) {
                        InputRow(
                            "Lock PIN", pin, { pin = it.filter(Char::isDigit) },
                            placeholder = "Digits only", secret = true, keyboard = KeyboardType.NumberPassword,
                        )
                        Row(
                            Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = SolusSpace.S8),
                            horizontalArrangement = Arrangement.spacedBy(SolusSpace.S8),
                        ) {
                            SolusButton(
                                "Save PIN",
                                {
                                    if (pin.length >= 4) {
                                        SecureStore.put(ctx, "lock_pin", pin); pin = ""; pinNote = "PIN saved."
                                    } else {
                                        pinNote = "A PIN has at least 4 digits."
                                    }
                                },
                                Modifier.weight(1f), size = ButtonSize.Small,
                            )
                            SolusButton(
                                "Remove",
                                { SecureStore.remove(ctx, "lock_pin"); pinNote = "PIN removed." },
                                Modifier.weight(1f), kind = ButtonKind.Secondary, size = ButtonSize.Small,
                            )
                        }
                        FooterNote(pinNote, Modifier.padding(start = 16.dp, bottom = SolusSpace.S8))
                    }
                }
                Spacer(Modifier.height(SolusSpace.S24))
            }
        }
    }
}

private val keyNames = listOf(
    "OPENROUTER_API_KEY" to "OpenRouter",
    "NVIDIA_API_KEY" to "NVIDIA",
    "NVIDIA_API_KEY_2" to "NVIDIA (2nd)",
    "GEMINI_API_KEY" to "Gemini",
    "GROQ_API_KEY" to "Groq",
)

@Composable
fun SettingsScreen() {
    val ctx = LocalContext.current
    var showNotices by remember { mutableStateOf(false) }
    if (showNotices) {
        NoticesScreen { showNotices = false }
        return
    }
    var url by remember { mutableStateOf(Prefs.agentUrl(ctx)) }
    var token by remember { mutableStateOf("") }
    var note by remember { mutableStateOf(if (Prefs.agentToken(ctx).isEmpty()) "No agent token saved." else "Agent token saved.") }
    var uid by remember { mutableStateOf(Prefs.text(ctx, "tg_user")) }
    var tgNote by remember { mutableStateOf("") }
    PageBackground {
        Column(Modifier.fillMaxSize()) {
            TopBar("Settings")
            Column(
                Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState())
                    .padding(horizontal = SolusSpace.Page),
            ) {
                Spacer(Modifier.height(SolusSpace.S4))
                GroupLabel("Agent connection")
                GroupCard(note = note) {
                    InputRow("URL", url, { url = it }, placeholder = Prefs.DEFAULT_AGENT_URL, first = true, keyboard = KeyboardType.Uri)
                    InputRow("Token", token, { token = it }, placeholder = "Empty keeps the saved one", secret = true)
                    Row(Modifier.fillMaxWidth().padding(16.dp)) {
                        SolusButton(
                            "Save and reconnect",
                            { Prefs.saveAgent(ctx, url, token); token = ""; note = "Saved."; Session.restart(ctx) },
                            Modifier.fillMaxWidth(), size = ButtonSize.Medium,
                        )
                    }
                }
                GroupLabel("API keys")
                GroupCard(note = "Stored encrypted on this phone (Android Keystore). The agent reads them once it runs inside this app.") {
                    keyNames.forEachIndexed { i, (name, label) -> KeyRow(name, label, first = i == 0) }
                }
                GroupLabel("Telegram")
                GroupCard(note = tgNote.ifEmpty { "Optional. Connect the agent's Telegram bot. The agent restarts when both are saved." }) {
                    KeyRow("TELEGRAM_BOT_TOKEN", "Bot token", first = true, onSaved = { restartAgent(ctx) { tgNote = it } })
                    InputRow("User ID", uid, { uid = it.filter(Char::isDigit) }, placeholder = "Your Telegram user ID", keyboard = KeyboardType.Number, labelWidth = 108.dp)
                    Row(Modifier.fillMaxWidth().padding(16.dp)) {
                        SolusButton(
                            "Save user ID",
                            { Prefs.setText(ctx, "tg_user", uid); restartAgent(ctx) { tgNote = it } },
                            Modifier.fillMaxWidth(), size = ButtonSize.Medium,
                        )
                    }
                }
                GroupLabel("About")
                GroupCard {
                    ListRow(
                        SolusIcons.Doc, "Third-party notices",
                        subtitle = "FreeType 2.9.1 and its licence.",
                        first = true,
                        onClick = { showNotices = true },
                    )
                }
                Spacer(Modifier.height(SolusSpace.S24))
            }
        }
    }
}

@Composable
private fun KeyRow(name: String, label: String, first: Boolean = false, onSaved: () -> Unit = {}) {
    val ctx = LocalContext.current
    val store = "key:$name"
    var v by remember { mutableStateOf("") }
    var saved by remember { mutableStateOf(SecureStore.has(ctx, store)) }
    InputRow(
        label, v, { v = it },
        placeholder = if (saved) "Saved" else "Not set",
        first = first, secret = true, labelWidth = 108.dp,
        trailing = {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                SolusButton(
                    "Save",
                    { if (v.isNotBlank()) { SecureStore.put(ctx, store, v.trim()); v = ""; saved = true; onSaved() } },
                    size = ButtonSize.Small, enabled = v.isNotBlank(),
                )
                if (saved) {
                    SolusButton("Remove", { SecureStore.remove(ctx, store); saved = false; onSaved() }, kind = ButtonKind.Text, size = ButtonSize.Small)
                }
            }
        },
    )
}

/** Restarts the embedded agent (off the main thread) so a config change, like saved Telegram details, takes effect. */
private fun restartAgent(ctx: android.content.Context, onDone: (String) -> Unit) {
    if (!PythonHost.running) { onDone("Saved. The agent picks it up when it starts."); return }
    Thread {
        PythonHost.stop()
        val s = PythonHost.start(ctx)
        Session.restart(ctx)
        onDone("Saved. Agent restarted: $s")
    }.start()
}

@Composable
fun Onboarding(onDone: () -> Unit) {
    val ctx = LocalContext.current
    val c = SolusTheme.colors
    // Needed for the phone-control keepalive notification on Android 13+.
    val notifPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
    LaunchedEffect(Unit) {
        if (Build.VERSION.SDK_INT >= 33) notifPermission.launch(android.Manifest.permission.POST_NOTIFICATIONS)
    }
    PageBackground {
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = SolusSpace.Page)) {
            Spacer(Modifier.height(SolusSpace.S24))
            Text("Solus", style = SolusType.LargeTitle, color = c.ink)
            Text("Your agent, on this phone.", Modifier.padding(top = SolusSpace.S4), style = SolusType.Body, color = c.ink3)
            Spacer(Modifier.height(SolusSpace.S24))
            GroupLabel("Setup")
            GroupCard {
                ListRow(
                    SolusIcons.Phone, "Turn on phone control",
                    subtitle = "Enable the Solus accessibility service so the agent can use the phone.",
                    first = true,
                )
                ListRow(
                    SolusIcons.Key, "Add your keys",
                    subtitle = "In Settings: agent URL and token, API keys, optionally Telegram.",
                )
                ListRow(
                    SolusIcons.ListChecks, "Choose services",
                    subtitle = "In Services: switch phone control on or off, opt in to working while locked.",
                )
            }
            Spacer(Modifier.height(SolusSpace.S12))
            SolusButton(
                "Open accessibility settings",
                { ctx.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) },
                Modifier.fillMaxWidth(), kind = ButtonKind.Tonal, size = ButtonSize.Medium,
            )
            Spacer(Modifier.height(SolusSpace.S8))
            SolusButton("Get started", onDone, Modifier.fillMaxWidth())
            Spacer(Modifier.height(SolusSpace.S24))
        }
    }
}
