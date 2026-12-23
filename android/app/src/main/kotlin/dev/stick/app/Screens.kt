package dev.stick.app

import android.content.Intent
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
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
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.snapshotFlow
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
import dev.stick.app.a11y.CommandServer
import dev.stick.app.a11y.Doze
import dev.stick.app.a11y.StickAccessibilityService
import dev.stick.app.ui.components.BarIconButton
import dev.stick.app.ui.components.ButtonKind
import dev.stick.app.ui.components.ButtonSize
import dev.stick.app.ui.components.FooterNote
import dev.stick.app.ui.components.GroupCard
import dev.stick.app.ui.components.GroupLabel
import dev.stick.app.ui.components.InputRow
import dev.stick.app.ui.components.ListRow
import dev.stick.app.ui.components.PageBackground
import dev.stick.app.ui.components.PillTone
import dev.stick.app.ui.components.RowValue
import dev.stick.app.ui.components.StickButton
import dev.stick.app.ui.components.StickSwitch
import dev.stick.app.ui.components.StickTextField
import dev.stick.app.ui.components.StatusPill
import dev.stick.app.ui.components.TopBar
import dev.stick.app.ui.components.ValueTone
import dev.stick.app.ui.components.pageBackground
import dev.stick.app.ui.theme.StickIcons
import dev.stick.app.ui.theme.StickShapes
import dev.stick.app.ui.theme.StickSpace
import dev.stick.app.ui.theme.StickTheme
import dev.stick.app.ui.theme.StickType
import dev.stick.core.ChatState
import dev.stick.core.DozeExemption
import dev.stick.core.SettingRow
import dev.stick.core.Timeline
import dev.stick.core.ToolSteps
import kotlinx.coroutines.launch

@Composable
fun ChatScreen() {
    val c = StickTheme.colors
    var draft by remember { mutableStateOf("") }
    val list = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val items = Session.items
    // Day separators in his own zone (plan 5.5); the grouping is Timeline's, tested in core.
    val zone = remember { java.time.ZoneId.systemDefault() }
    val nowMs = System.currentTimeMillis()
    val rows = remember(items.size, nowMs / 60_000) { Timeline.rows(items.map { it.at }, zone, nowMs) }
    val turnOn = Session.action == ChatState.Action.STOP || Session.draft.isNotEmpty()
    val showSteps = turnOn && Session.steps.isNotEmpty()
    val live = Session.working || Session.draft.isNotEmpty()
    // The list's last row: the empty state, the messages with their day rows, the turn's tools, the draft.
    val lastRow = (if (items.isEmpty()) 1 else 0) + rows.size + (if (showSteps) 1 else 0) + (if (live) 1 else 0) - 1
    // Follow the bottom only while he is there; scrolling up stops it, and arrivals then count as
    // unseen until he comes back (Timeline.Unseen, tested in core).
    val unseen = remember { Timeline.Unseen() }
    var unseenCount by remember { mutableIntStateOf(0) }
    var follow by remember { mutableStateOf(true) }
    val atBottom by remember {
        derivedStateOf {
            val info = list.layoutInfo
            val last = info.visibleItemsInfo.lastOrNull()?.index ?: 0
            info.totalItemsCount == 0 || last >= info.totalItemsCount - 1
        }
    }
    LaunchedEffect(list) {
        snapshotFlow { list.isScrollInProgress to atBottom }.collect { (moving, bottom) ->
            if (bottom) follow = true else if (moving) follow = false
            unseen.scrolled(bottom)
            unseenCount = unseen.count
        }
    }
    LaunchedEffect(items.size) {
        items.lastOrNull()?.let { unseen.arrived(it.who == "You"); unseenCount = unseen.count }
    }
    // Follow the draft as it grows (re-keyed every ~160 chars), not just when it appears (12-19).
    LaunchedEffect(items.size, live, showSteps, Session.draft.length / 160) {
        val mine = items.lastOrNull()?.who == "You"
        if (lastRow >= 0 && (follow || mine)) list.animateScrollToItem(lastRow)
    }
    PageBackground {
        Column(Modifier.fillMaxSize()) {
            TopBar("Stick", subtitle = if (Session.paused) "${Session.status} · automatic work paused" else Session.status)
            Session.banner?.let { ConnectionBanner(it, Session.connection) }
            for (a in Session.approvals) {
                GroupCard(Modifier.padding(horizontal = StickSpace.Page)) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(StickSpace.S8)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text("Approval needed", Modifier.weight(1f), style = StickType.BodyStrong, color = c.ink)
                            StatusPill(a.risk, tone = PillTone.Warn)
                        }
                        if (a.summary.isNotEmpty()) Text(a.summary, style = StickType.Caption, color = c.ink2)
                        Row(horizontalArrangement = Arrangement.spacedBy(StickSpace.S8)) {
                            StickButton("Approve", { Session.decide(a, true) }, Modifier.weight(1f), size = ButtonSize.Medium)
                            StickButton("Deny", { Session.decide(a, false) }, Modifier.weight(1f), kind = ButtonKind.Secondary, size = ButtonSize.Medium)
                        }
                    }
                }
            }
            Box(Modifier.weight(1f).fillMaxWidth()) {
                LazyColumn(
                    state = list,
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(horizontal = StickSpace.Page, vertical = StickSpace.S8),
                    verticalArrangement = Arrangement.spacedBy(StickSpace.S8),
                ) {
                    if (items.isEmpty()) {
                        item("empty") { ChatEmptyState(onPick = { Session.send(it) }) }
                    }
                    items(rows, key = { r ->
                        when (r) {
                            is Timeline.Row.Day -> "day:" + r.label
                            is Timeline.Row.Message -> items.getOrNull(r.index)?.id ?: ("gone:" + r.index)
                        }
                    }) { r ->
                        when (r) {
                            is Timeline.Row.Day -> DayHeader(r.label)
                            is Timeline.Row.Message -> items.getOrNull(r.index)?.let { ChatBubble(it) }
                        }
                    }
                    // The tools this turn is using, one bubble, collapsed (plan 5.2).
                    if (showSteps) {
                        item("steps") { ToolStepsBubble(Session.steps.toList()) }
                    }
                    // The reply as it is written replaces the pulse once the first delta lands (12-19).
                    if (Session.draft.isNotEmpty()) {
                        item("draft") { DraftBubble(Session.draft) }
                    } else if (Session.working) {
                        item("working") { WorkingBubble() }
                    }
                }
                if (!atBottom && lastRow > 0) {
                    JumpToNewest(unseenCount, Modifier.align(Alignment.BottomEnd).padding(StickSpace.S8)) {
                        scope.launch { list.animateScrollToItem(lastRow) }
                    }
                }
            }
            Row(
                Modifier.fillMaxWidth().pageBackground(c.bg).imePadding()
                    .padding(start = StickSpace.Page, end = StickSpace.S8, top = StickSpace.S8, bottom = StickSpace.S8),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                StickTextField(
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
                                    // offline: the text stays in the box, never sent into a dead link (5.4)
                                    if (t.isNotEmpty() && Session.action != ChatState.Action.DISABLED) { Session.send(t); draft = "" }
                                }
                                true
                            } else false
                        },
                    placeholder = { Text("Message") }, maxLines = 4,
                    keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(imeAction = androidx.compose.ui.text.input.ImeAction.Send),
                    keyboardActions = androidx.compose.foundation.text.KeyboardActions(onSend = {
                        val t = draft.trim()
                        if (t.isNotEmpty() && Session.action != ChatState.Action.DISABLED) { Session.send(t); draft = "" }
                    }),
                )
                Spacer(Modifier.width(StickSpace.S4))
                // Send turns into stop while a turn runs (plan 5.4). Text in the box while a turn runs is a
                // message for that turn, so the button sends it; stop shows only with an empty box.
                when {
                    Session.action == ChatState.Action.DISABLED ->
                        BarIconButton(StickIcons.Up, "Send", onClick = {}, enabled = false)
                    Session.action == ChatState.Action.STOP && draft.isBlank() ->
                        BarIconButton(StickIcons.Stop, "Stop", onClick = { Session.stopTurn() })
                    else -> BarIconButton(StickIcons.Up, "Send", onClick = {
                        val t = draft.trim()
                        if (t.isNotEmpty()) { Session.send(t); draft = "" }
                    })
                }
            }
        }
    }
}

@Composable
private fun ConnectionBanner(text: String, state: ChatState.Connection) {
    val c = StickTheme.colors
    // One slim line under the bar, never a dialog (plan 5.3; Hermes Mobile's ChatConnectionBanner shape).
    val (bg, fg) = when (state) {
        ChatState.Connection.OFFLINE -> c.warnSoft to c.warn
        else -> c.fill to c.ink2
    }
    Text(
        text,
        Modifier.fillMaxWidth().background(bg).padding(horizontal = StickSpace.Page, vertical = 6.dp),
        style = StickType.Caption, color = fg,
    )
}

@Composable
private fun DayHeader(label: String) {
    Box(Modifier.fillMaxWidth().padding(vertical = 4.dp), contentAlignment = Alignment.Center) {
        Text(label, style = StickType.Caption, color = StickTheme.colors.ink3)
    }
}

@Composable
private fun JumpToNewest(unseen: Int, modifier: Modifier = Modifier, onClick: () -> Unit) {
    val c = StickTheme.colors
    Row(
        modifier.background(c.fill, androidx.compose.foundation.shape.RoundedCornerShape(50))
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(StickSpace.S4),
    ) {
        if (unseen > 0) Text(if (unseen == 1) "1 new" else "$unseen new", style = StickType.Caption, color = c.ink2)
        androidx.compose.material3.Icon(StickIcons.Down, contentDescription = "Jump to the newest", tint = c.ink2)
    }
}

private fun stepMark(s: ToolSteps.State): String = when (s) {
    ToolSteps.State.RUNNING -> " …"
    ToolSteps.State.OK -> ""
    ToolSteps.State.FAILED -> " (failed)"
    ToolSteps.State.UNFINISHED -> " (not finished)"
}

@Composable
private fun ToolStepsBubble(steps: List<ToolSteps.Step>) {
    val c = StickTheme.colors
    // Collapsed: the newest step with its preview; open: every step (Hermes Mobile's ToolBubble shape).
    var open by remember { mutableStateOf(false) }
    val head = steps.last()
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.Start) {
        Column(
            Modifier.widthIn(max = 320.dp)
                .background(c.fill, StickShapes.AnswerBubble)
                .clickable { open = !open }
                .padding(horizontal = 13.dp, vertical = 9.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            if (open) {
                steps.forEach { s ->
                    Text(s.header + stepMark(s.state), style = StickType.Caption, color = c.ink2)
                    if (s.preview.isNotEmpty()) Text(s.preview, style = StickType.Hint, color = c.ink3, maxLines = 2)
                }
            } else {
                val more = steps.size - 1
                Text(
                    head.header + stepMark(head.state) + if (more > 0) " · $more more" else "",
                    style = StickType.Caption, color = c.ink2,
                )
                if (head.preview.isNotEmpty()) Text(head.preview, style = StickType.Hint, color = c.ink3, maxLines = 1)
            }
        }
    }
}

@Composable
private fun ChatBubble(m: ChatItem) {
    val c = StickTheme.colors
    if (m.who == "You") {
        // User: right-aligned bubble, faint accent over the page, tail at the bottom right (Mika's user bubble).
        // The agent's reaction is on the owner's message, so its chip sits under this bubble (12-19).
        Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.End) {
            Box(
                Modifier.widthIn(max = 320.dp)
                    .background(c.userBubble, StickShapes.UserBubble),
            ) {
                SelectionContainer {
                    Text(m.text, Modifier.padding(horizontal = 13.dp, vertical = 9.dp), style = StickType.Body, color = c.ink)
                }
            }
            if (m.react != null) {
                Box(
                    Modifier.padding(end = 10.dp, top = 2.dp)
                        .background(c.fill, androidx.compose.foundation.shape.RoundedCornerShape(50))
                        .padding(horizontal = 7.dp, vertical = 1.dp),
                ) {
                    Text(m.react, style = StickType.Caption, color = c.ink2)
                }
            }
        }
    } else {
        // Agent: left-aligned answer bubble (Mika's AnswerBubble: full rounding, tail bottom left),
        // markdown-rendered like Mika's answers, with the react as a small emoji chip underneath.
        Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.Start) {
            Box(
                Modifier.widthIn(max = 320.dp)
                    .background(c.answer, StickShapes.AnswerBubble),
            ) {
                dev.stick.app.ui.MarkdownText(m.text, StickType.Body, Modifier.padding(horizontal = 13.dp, vertical = 9.dp))
            }
            if (m.react != null) {
                Box(
                    Modifier.padding(start = 10.dp, top = 2.dp)
                        .background(c.fill, androidx.compose.foundation.shape.RoundedCornerShape(50))
                        .padding(horizontal = 7.dp, vertical = 1.dp),
                ) {
                    Text(m.react, style = StickType.Caption, color = c.ink2)
                }
            }
        }
    }
}

@Composable
private fun ChatEmptyState(onPick: (String) -> Unit) {
    val c = StickTheme.colors
    Column(
        Modifier.fillMaxWidth().padding(top = 96.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(StickSpace.S8),
    ) {
        Text("Ask Stick anything", style = StickType.Title, color = c.ink)
        Text("It can chat, read the screen, open web pages and run the services you turn on.", style = StickType.Caption, color = c.ink3)
        Spacer(Modifier.height(StickSpace.S8))
        listOf(
            "What's on my screen?",
            "Open https://example.com and summarize it",
            "What can you do on this phone?",
        ).forEach { idea ->
            StickButton(idea, { onPick(idea) }, kind = ButtonKind.Tonal, size = ButtonSize.Medium)
        }
    }
}

@Composable
private fun DraftBubble(text: String) {
    val c = StickTheme.colors
    // The answer bubble's look, rendered with the streaming preview (half-written markdown closed for
    // display only). The final "reply" event replaces it with the authoritative text (12-19).
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.Start) {
        Box(Modifier.widthIn(max = 320.dp).background(c.answer, StickShapes.AnswerBubble)) {
            dev.stick.app.ui.MarkdownText(text, StickType.Body, Modifier.padding(horizontal = 13.dp, vertical = 9.dp), streaming = true)
        }
    }
}

@Composable
private fun WorkingBubble() {
    val c = StickTheme.colors
    // The pulse until the first delta of the reply lands; DraftBubble takes over from there (12-19).
    val dots = listOf(".", "..", "...")
    var i by remember { mutableIntStateOf(0) }
    LaunchedEffect(Unit) { while (true) { kotlinx.coroutines.delay(450); i = (i + 1) % 3 } }
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.Start) {
        Box(Modifier.background(c.answer, StickShapes.AnswerBubble)) {
            Text("working" + dots[i], Modifier.padding(horizontal = 13.dp, vertical = 9.dp), style = StickType.Body, color = c.ink3)
        }
    }
}

@Composable
fun ServicesScreen() {
    val ctx = LocalContext.current
    val c = StickTheme.colors
    var tick by remember { mutableIntStateOf(0) }
    var phone by remember { mutableStateOf(Prefs.flag(ctx, Prefs.PHONE_CONTROL, true)) }
    var locked by remember { mutableStateOf(Prefs.flag(ctx, Prefs.LOCKED_OPS, false)) }
    var browser by remember { mutableStateOf(Prefs.flag(ctx, Prefs.BACKGROUND_BROWSER, true)) }
    var pin by remember { mutableStateOf("") }
    var pinNote by remember { mutableStateOf(if (SecureStore.has(ctx, "lock_pin")) "PIN saved." else "No PIN saved.") }
    val running = tick >= 0 && StickAccessibilityService.instance != null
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
                    .padding(horizontal = StickSpace.Page),
            ) {
                Spacer(Modifier.height(StickSpace.S4))
                GroupLabel("Phone control")
                GroupCard {
                    ListRow(
                        StickIcons.Phone, "Phone control",
                        subtitle = "Lets the agent read the screen, tap, swipe, type and open apps.",
                        first = true,
                        trailing = { StickSwitch(phone, { phone = it; Prefs.setFlag(ctx, Prefs.PHONE_CONTROL, it) }) },
                    )
                    ListRow(
                        StickIcons.Check, "Accessibility service",
                        subtitle = if (running) "Stick phone control service is running." else "Turn on the Stick service in Android settings.",
                        trailing = { RowValue(if (running) "Running" else "Off", tone = if (running) ValueTone.Ok else ValueTone.Warn) },
                    )
                    ListRow(StickIcons.Terminal, "Command socket", trailing = { RowValue("127.0.0.1:${CommandServer.PORT}") })
                    Box(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp)) {
                        // The only place this token is readable: the prefs file holds it Keystore-encrypted.
                        SelectionContainer {
                            Text("Phone token: ${Prefs.phoneToken(ctx)}", style = StickType.Caption, color = c.ink2)
                        }
                    }
                    ListRow(
                        StickIcons.Spark, "Background browsing",
                        subtitle = "Browser tools for the agent. Needs a Chromium CDP backend on the device; without one the tools say so instead of failing.",
                        trailing = {
                            StickSwitch(browser, {
                                browser = it
                                Prefs.setFlag(ctx, Prefs.BACKGROUND_BROWSER, it)
                                restartAgent(ctx) { }
                            })
                        },
                    )
                    ListRow(
                        StickIcons.Spark, "Stick agent",
                        subtitle = PythonHost.status,
                        trailing = { RowValue(if (PythonHost.running) "On" else "Off", tone = if (PythonHost.running) ValueTone.Ok else ValueTone.Plain) },
                    )
                    ListRow(
                        StickIcons.Leaf, "Battery optimisation",
                        subtitle = dozeNote.ifEmpty { DozeExemption.detail(doze) },
                        trailing = {
                            RowValue(
                                DozeExemption.label(doze),
                                tone = if (doze == DozeExemption.State.EXEMPT) ValueTone.Ok else ValueTone.Warn,
                            )
                        },
                    )
                    if (DozeExemption.offerRequest(doze)) {
                        Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = StickSpace.S8)) {
                            // Only on the owner's tap: the system dialog is theirs to answer, never raised on its own.
                            StickButton(
                                "Allow in background",
                                {
                                    dozeNote = if (Doze.open(ctx) { dozeAsk.launch(it) }) ""
                                    else "This phone has no battery optimisation screen. Set Stick to Unrestricted in its App info."
                                },
                                Modifier.fillMaxWidth(), kind = ButtonKind.Tonal, size = ButtonSize.Small,
                            )
                        }
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(StickSpace.S8)) {
                    StickButton(
                        "Accessibility settings",
                        { ctx.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) },
                        Modifier.weight(1f), kind = ButtonKind.Tonal, size = ButtonSize.Medium,
                    )
                    StickButton("Refresh", { tick++ }, Modifier.weight(1f), kind = ButtonKind.Secondary, size = ButtonSize.Medium)
                }
                Spacer(Modifier.height(StickSpace.S8))
                StickButton(
                    "Restart agent",
                    { Thread { PythonHost.stop(); PythonHost.start(ctx); Session.restart(ctx); tick++ }.start() },
                    Modifier.fillMaxWidth(), kind = ButtonKind.Tonal, size = ButtonSize.Medium,
                )
                Spacer(Modifier.height(StickSpace.S20))
                GroupLabel("Phone token")
                GroupCard(note = "Give this token to the agent only. Anyone holding it can drive this phone.") {
                    SelectionContainer {
                        Text(Prefs.phoneToken(ctx), Modifier.fillMaxWidth().padding(16.dp), style = StickType.Caption, color = c.ink2)
                    }
                }
                Spacer(Modifier.height(StickSpace.S8))
                GroupLabel("Locked phone")
                GroupCard(
                    note = "Off by default. Uses more battery and resources. When on, Stick wakes the screen and types " +
                        "your lock PIN to unlock the phone, then locks it again. The PIN is stored encrypted on this " +
                        "phone (Android Keystore) and used only for this. Anyone who can control Stick can then unlock " +
                        "your phone.",
                ) {
                    ListRow(
                        StickIcons.Moon, "Work while the phone is locked",
                        subtitle = "Tasks that need an unlock say so when this is off.",
                        first = true,
                        trailing = { StickSwitch(locked, { locked = it; Prefs.setFlag(ctx, Prefs.LOCKED_OPS, it) }) },
                    )
                    if (locked) {
                        InputRow(
                            "Lock PIN", pin, { pin = it.filter(Char::isDigit) },
                            placeholder = "Digits only", secret = true, keyboard = KeyboardType.NumberPassword,
                        )
                        Row(
                            Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = StickSpace.S8),
                            horizontalArrangement = Arrangement.spacedBy(StickSpace.S8),
                        ) {
                            StickButton(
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
                            StickButton(
                                "Remove",
                                { SecureStore.remove(ctx, "lock_pin"); pinNote = "PIN removed." },
                                Modifier.weight(1f), kind = ButtonKind.Secondary, size = ButtonSize.Small,
                            )
                        }
                        FooterNote(pinNote, Modifier.padding(start = 16.dp, bottom = StickSpace.S8))
                    }
                }
                Spacer(Modifier.height(StickSpace.S24))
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
                    .padding(horizontal = StickSpace.Page),
            ) {
                Spacer(Modifier.height(StickSpace.S4))
                GroupLabel("Agent connection")
                GroupCard(note = note) {
                    InputRow("URL", url, { url = it }, placeholder = Prefs.DEFAULT_AGENT_URL, first = true, keyboard = KeyboardType.Uri)
                    InputRow("Token", token, { token = it }, placeholder = "Empty keeps the saved one", secret = true)
                    Row(Modifier.fillMaxWidth().padding(16.dp)) {
                        StickButton(
                            "Save and reconnect",
                            { Prefs.saveAgent(ctx, url, token); token = ""; note = "Saved."; Session.restart(ctx) },
                            Modifier.fillMaxWidth(), size = ButtonSize.Medium,
                        )
                    }
                }
                SettingsGroups()
                GroupLabel("API keys")
                GroupCard(note = "Stored encrypted on this phone (Android Keystore). The agent reads them once it runs inside this app.") {
                    keyNames.forEachIndexed { i, (name, label) -> KeyRow(name, label, first = i == 0) }
                }
                GroupLabel("Telegram")
                GroupCard(note = tgNote.ifEmpty { "Optional. Connect the agent's Telegram bot. The agent restarts when both are saved." }) {
                    KeyRow("TELEGRAM_BOT_TOKEN", "Bot token", first = true, onSaved = { restartAgent(ctx) { tgNote = it } })
                    InputRow("User ID", uid, { uid = it.filter(Char::isDigit) }, placeholder = "Your Telegram user ID", keyboard = KeyboardType.Number, labelWidth = 108.dp)
                    Row(Modifier.fillMaxWidth().padding(16.dp)) {
                        StickButton(
                            "Save user ID",
                            { Prefs.setText(ctx, "tg_user", uid); restartAgent(ctx) { tgNote = it } },
                            Modifier.fillMaxWidth(), size = ButtonSize.Medium,
                        )
                    }
                }
                Spacer(Modifier.height(StickSpace.S24))
            }
        }
    }
}

/**
 * What Stick may do and how he likes it, read from the agent (plan 5.7, VISION rule 49): limits
 * first, then preferences. Read-only here; he changes one by saying so in the chat.
 */
@Composable
private fun SettingsGroups() {
    LaunchedEffect(Unit) { Session.loadSettings() }
    val groups = Session.settings
    if (groups == null) {
        if (Session.settingsNote.isNotEmpty()) FooterNote(Session.settingsNote)
        return
    }
    if (groups.limits.isNotEmpty()) {
        GroupLabel("Limits")
        GroupCard { groups.limits.forEachIndexed { i, r -> SettingLine(r, i == 0) } }
    }
    if (groups.preferences.isNotEmpty()) {
        GroupLabel("Preferences")
        GroupCard(note = "To change one, tell Stick in the chat.") {
            groups.preferences.forEachIndexed { i, r -> SettingLine(r, i == 0) }
        }
    }
}

@Composable
private fun SettingLine(r: SettingRow, first: Boolean) {
    ListRow(
        icon = null,
        title = r.what.ifEmpty { r.key },
        subtitle = r.takes.ifEmpty { null },
        first = first,
        detail = r.value.ifEmpty { null },
    )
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
                StickButton(
                    "Save",
                    { if (v.isNotBlank()) { SecureStore.put(ctx, store, v.trim()); v = ""; saved = true; onSaved() } },
                    size = ButtonSize.Small, enabled = v.isNotBlank(),
                )
                if (saved) {
                    StickButton("Remove", { SecureStore.remove(ctx, store); saved = false; onSaved() }, kind = ButtonKind.Text, size = ButtonSize.Small)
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
    val c = StickTheme.colors
    // Needed for the phone-control keepalive notification on Android 13+.
    val notifPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
    LaunchedEffect(Unit) {
        if (Build.VERSION.SDK_INT >= 33) notifPermission.launch(android.Manifest.permission.POST_NOTIFICATIONS)
    }
    PageBackground {
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = StickSpace.Page)) {
            Spacer(Modifier.height(StickSpace.S24))
            Text("Stick", style = StickType.LargeTitle, color = c.ink)
            Text("Your agent, on this phone.", Modifier.padding(top = StickSpace.S4), style = StickType.Body, color = c.ink3)
            Spacer(Modifier.height(StickSpace.S24))
            GroupLabel("Setup")
            GroupCard {
                ListRow(
                    StickIcons.Phone, "Turn on phone control",
                    subtitle = "Enable the Stick accessibility service so the agent can use the phone.",
                    first = true,
                )
                ListRow(
                    StickIcons.Key, "Add your keys",
                    subtitle = "In Settings: agent URL and token, API keys, optionally Telegram.",
                )
                ListRow(
                    StickIcons.ListChecks, "Choose services",
                    subtitle = "In Services: switch phone control on or off, opt in to working while locked.",
                )
            }
            Spacer(Modifier.height(StickSpace.S12))
            StickButton(
                "Open accessibility settings",
                { ctx.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) },
                Modifier.fillMaxWidth(), kind = ButtonKind.Tonal, size = ButtonSize.Medium,
            )
            Spacer(Modifier.height(StickSpace.S8))
            StickButton("Get started", onDone, Modifier.fillMaxWidth())
            Spacer(Modifier.height(StickSpace.S24))
        }
    }
}
