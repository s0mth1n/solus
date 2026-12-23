# Stick UI queue (parked, ready to resume) - Hermes Mobile direction

Owner order (2026-12-06, 9:26 PM): no app UI work until the builder's feature list is done.
Owner order (11:33 PM): when released, build the UI like Hermes Mobile (Hy4ri/hermes-mobile,
Apache-2.0; working copy studied from s0mth1n/hermes-mobile-fix at e747365), replacing the mika
UI direction. This file prepares each queued item so work can start immediately when released.
Hermes file references are paths under app/src/main/java/com/m57/hermescontrol/ in that repo.

## Design language (from DESIGN.md and theme/)
Material 3 Expressive, adapted for a developer tool: technical, utilitarian, crisp; flat surfaces;
explicit states; information density without hurting accessibility; zero fluff. Semantic theme
tokens only (no copied hex), theme presets via ThemeRegistry + theme/presets/, status colors via
HermesStatusColors, typography/spacing/shapes/motion tokens in theme/. Composer action targets are
48dp; the primary action morphs voice -> send -> stop with fast spatial motion; the model/reasoning
pill moves to its own line at narrow widths or large system text. Animations respect the platform
animator duration scale (no independent animation loops).

## Queue, in start order

### 0. Theme foundation
- Replace the mika-derived StickTheme with a Material 3 scheme: dynamic color (Material You) on
  Android 12+, static fallback presets adapted from theme/presets/. Keep the Stick name and accent.
- Map our components (TopBar, GroupCard, ListRow, StickButton, StickTextField, StatusPill) onto
  Material 3 surfaces/typography instead of mika's custom look. Screens stay; the skin changes.

### 1. Chat screen (ui/chat/ChatScreen.kt + ui/chat/components/)
- Model picker chip (ui/chat/ChatModelSwitchDelegate.kt): a pill over the composer showing the
  active provider; tapping opens a picker. Agent-side need: the app API must expose the provider
  list and accept a switch. Ask the builder first; if not available, show the active provider as a
  read-only pill.
- Message kinds: user bubble (UserBubble.kt), agent answer with markdown (our MarkdownText stays),
  tool calls as collapsible tool bubbles with header + preview (ToolBubble.kt, ToolBubbleHeader.kt,
  ToolBubblePreview.kt) driven by the tool_call events main already emits, and system/notice lines
  (SystemBubble.kt, GatewayNoticeUi.kt) for connection and pause state.
- Live streaming draft: done 12-19. Core's ReplyDraft folds the agent's delta events and the chat
  shows them in DraftBubble (Screens.kt) with the streaming markdown preview; the working bubble
  shows only until the first delta.
- Connection banner (components/ChatConnectionBanner.kt): a slim banner for offline/reconnecting
  instead of only the TopBar subtitle.
- Jump-to-bottom FAB (components/ChatScrollFab.kt), message timestamps (MessageTimestamp.kt),
  long-press reactions/menu (components/ChatReactions.kt; we already render reacts as chips).
- Code blocks as cards with syntax highlight (components/CodeBlockCard.kt) if cheap; else keep
  MarkdownText's code style.

### 2. Composer (ui/chat/components/ChatComposer.kt)
- Rounded input capsule: leading "+" opening an attachment/actions sheet, mic button for voice
  input (SpeechInputHelper.kt / VoiceNoteRecorder.kt - voice note capture is app-side, transcription
  would be an agent-side ask; confirm with the owner before building mic), primary action morphing
  send <-> stop wired to the app API stop endpoint (landed in main 55e89ca).
- Keep our device-verified behavior: IME Send, hardware Enter sends, Shift/Alt+Enter newline,
  composer clamped so the list keeps its space.

### 3. Drawer (ui/common/HermesScaffold.kt, ui/sessions/SessionsScreen.kt)
- Modal navigation drawer: sessions/conversations list with search. Agent-side need: the app API is
  single-conversation today; a drawer with history needs a conversation list and load endpoint.
  Ask the builder; until then the drawer holds navigation (Chat/Services/Settings) only.

### 4. Settings and connection (ui/connect/, ui/settings/, DESIGN.md settings index)
- Segmented Material list rows with tonal surfaces and titleMedium labels; current-value summaries.
- Connection section = our Agent connection card restyled; API keys and Telegram keep our
  Keystore-backed storage, restyled to the same row language.

### 5. Empty state (ui/common/StateViews.kt EmptyState, ui/landing/LandingScreen.kt)
- Centered empty chat: icon, one-line invite, suggestion chips (we already have chips; restyle to
  Material suggestion chips and rotate a few ideas).

### 6. Update banner - CONFLICT TO SETTLE BEFORE BUILDING
Hermes has an in-app update banner (ui/chat/components/ChatAppUpdateSection.kt, data/update/) that
checks for new releases. The owner's standing rule from the mika reuse says no update checker.
Plan: implement the banner VISUAL ONLY, shown when a check the owner explicitly triggers finds a
new build, or skip it entirely. Ask the owner when the UI is released. Default: skip.

## NOTICE plan
- Add to android/NOTICE: "Parts follow Hermes Mobile (https://github.com/Hy4ri/hermes-mobile),
  Copyright 2025-2026 Hy4ri and contributors, licensed under the Apache License 2.0. Adapted files
  say so in their header comment." Keep the existing mika credit for the files already reused.
- Adapt, don't wholesale-copy: no com.m57 package names, no Hermes services (gateway client,
  pairing, tunnel, billing, Play/F-Droid update code), no Hermes branding. Rebrand everything to
  Stick. Adapted files get the header: "Adapted from Hermes Mobile
  (https://github.com/Hy4ri/hermes-mobile, Apache-2.0). Modified for Stick." plus the NOTICE pointer.
- LICENSE: Hermes is Apache-2.0, compatible with the repo's Apache-2.0.

## Builder asks queued with this queue
1. Provider list + switch over the app API (model picker chip). Fallback: read-only pill.
2. Streaming draft deltas on the SSE stream (live answer rendering).
3. Conversation list/load endpoints (drawer history). Fallback: navigation-only drawer.
4. Voice note transcription path if the mic button is in scope (owner decision first).
