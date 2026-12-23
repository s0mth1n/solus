"""Config loading. One YAML file; secrets come from the environment, never the file."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field



# set while a config load has pointed the embedding lane at a model dir
_EMBED_OVERRIDE = [False]


def _flag(value, default: bool = True) -> bool:
    """A config value as a real bool.

    A WORD THAT MEANS OFF IS OFF (main 12-16). `enabled` was typed as a bool
    and nothing coerced it, so `enabled: "off"` - a quoted YAML value, or any
    JSON value, where the word stays a string - was truthy: the provider was
    called as if it were on, and the doctor warned that a provider he had
    turned off was "enabled but its key is not set". Unquoted YAML turns
    `off` into False by itself, which is why this only shows up in some files,
    and that inconsistency is the argument for coercing rather than trusting
    the parser."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in ("", "false", "off", "no", "0", "none", "disabled"):
            return False
        if word in ("true", "on", "yes", "1", "enabled"):
            return True
    return default


@dataclass
class Provider:
    name: str
    base_url: str
    api_key_env: str
    model: str
    max_tokens: int = 4096
    vision: bool = False
    cooldown_429: int = 60      # seconds to skip this provider after a 429
    cooldown_5xx: int = 30
    timeout: int = 120
    first_byte_timeout: int = 18   # front calls: dead-server cutoff (B2)
    light: bool = False         # aux model: internal calls only (AA)
    rpm: int = 0                # free-tier pace limit; 0 = unlimited
    tpm: int = 0                # tokens/minute budget; 0 = unlimited
    rpd: int = 0                # requests/day cap; 0 = unlimited
    tpd: int = 0                # tokens/day cap; 0 = unlimited
    price_in: float = 0.0       # USD per 1M prompt tokens (cost accounting)
    price_out: float = 0.0      # USD per 1M completion tokens
    # price this route from the models.dev catalog? True (the default) means
    # yes: an unpriced route is billed at the catalog's rate so the USD cap
    # can see it. False says the owner knows this route is free, so nothing
    # is looked up and its 0 stands - a free model whose id the catalog also
    # knows would otherwise carry a cost that is not real, and a false cost
    # that stops work that costs nothing is worse than a missing cost.
    price_from_catalog: bool = True
    keyless: bool = False       # endpoint allows anonymous calls (Kilo :free)
    context: int = 0            # model context window in tokens; 0 = unknown
    max_inflight: int = 0       # hard concurrency cap; 0 = no extra cap
    account: str = ""           # quota group; several keys = several entries
    enabled: bool = True        # False = kept in config but never called
    reasoning_levels: list = field(default_factory=list)  # e.g. low/medium/high
    free: bool | None = None    # price hint override; None = guess from limits
    catalog: bool = False       # made from an API-keys entry: callable only
                                # while pinned or listed as a fallback
    # how this endpoint wants its credential: bearer (default, every
    # OpenAI-compatible host), x_api_key (Anthropic and friends), api_key
    # (Azure-style header), none (no credential; same as keyless)
    auth_style: str = "bearer"
    extra_headers: dict = field(default_factory=dict)  # sent on every call
    # other model ids this same entry can serve; `model` stays the default
    # one, so the picker can offer them without a second entry
    models: list = field(default_factory=list)

    def min_interval(self) -> float:
        return 60.0 / self.rpm if self.rpm > 0 else 0.0

    def __post_init__(self) -> None:
        # one place, so a provider built from the config, from the app's own
        # API or from a test all mean the same thing by "off". All three
        # flags, because the mistake was in the boundary and not in the one
        # field that happened to show it first - and keyless is the sharpest
        # of them: it says the provider needs no credential at all.
        self.enabled = _flag(self.enabled)
        self.keyless = _flag(self.keyless, False)
        self.light = _flag(self.light, False)

    def api_key(self) -> str:
        return os.environ.get(self.api_key_env, "")

    def auth_headers(self) -> dict:
        """The credential headers this provider's endpoint expects, plus
        its own extra headers. Empty when there is no key (an unconfigured
        entry is skipped before the call) or the endpoint needs none."""
        style = (self.auth_style or "bearer").strip().lower()
        key = "" if self.keyless else self.api_key()
        if not key or style == "none":
            return dict(self.extra_headers or {})
        if style == "x_api_key":
            h = {"x-api-key": key}
        elif style == "api_key":
            h = {"api-key": key}
        else:
            h = {"Authorization": f"Bearer {key}"}
        h.update(self.extra_headers or {})
        return h

    def model_ids(self) -> list:
        """Every model id this entry can serve: its own list, or just the
        default `model` when none is given."""
        ids = [m for m in (self.models or []) if isinstance(m, str) and m]
        if not ids and self.model:
            ids = [self.model]
        return ids


def expand_provider_keys(raw_providers: list) -> list:
    """One provider entry with `api_key_envs: [A, B, C]` becomes one entry
    per key (name, name-k2, name-k3), each its own quota account, so a
    rate-bound free tier multiplies its requests per minute with the keys
    the owner has. The router already spreads load and fails over across
    entries; a key rate-limited or rejected cools down alone.

    AN EXPLICIT `account:` IS SHARED (12-16): when the owner declares the
    account a set of keys belongs to, every key of that set keeps the same
    account name, so the gateway counts the account's ceiling once instead
    of multiplying it by the number of keys. Keys on one account are one
    40 RPM tier, not two."""
    out = []
    for p in raw_providers:
        p = dict(p)
        envs = [e for e in (p.pop("api_key_envs", None) or []) if e]
        if not envs:
            out.append(Provider(**p))
            continue
        for i, env in enumerate(envs, 1):
            q = dict(p)
            q["api_key_env"] = env
            q["name"] = p["name"] if i == 1 else f"{p['name']}-k{i}"
            q["account"] = (p["account"] if p.get("account")
                            else f"{p['name']}-k{i}")
            out.append(Provider(**q))
    return out


@dataclass
class Config:
    telegram_token_env: str
    allowed_users: list[int]
    providers: list[Provider]
    data_dir: str = "./data"
    telegram_on: bool = False   # opt-in: telegram.enabled must be true
    telegram_unknown_senders: str = "silent"   # silent: strangers get
    # nothing at all (a deploy) | pair: an unknown DM gets a pairing code
    # WhatsApp Cloud API (12-16): off unless whatsapp.enabled is true, and it
    # only starts when its three credentials are in the secret store
    # (stick/whatsapp.py). The allowlist is the owner's numbers, E.164.
    whatsapp_on: bool = False
    whatsapp_allowed: list[str] = field(default_factory=list)
    whatsapp_host: str = "127.0.0.1"   # behind the TLS proxy; never 0.0.0.0
    whatsapp_port: int = 8790
    whatsapp_path: str = "/webhook"
    # the inbound hook endpoint (stick/hooks.py, #186): where it listens.
    # STICK_HOOK_HOST / STICK_HOOK_PORT in the environment still win
    hook_host: str = "127.0.0.1"
    hook_port: int = 8791
    # TELEGRAM USERBOT (row 126): a second identity that sends from his own
    # account. Off unless userbot.enabled is true AND a session path is set;
    # its session file lives under the data dir and is never the bot token
    # or its file (stick/userbot.py).
    userbot_on: bool = False
    userbot_session: str = ""
    # WHERE THE BOT TOKEN FILE COMES FROM (#187): telegram.token_file in the
    # config, with STICK_TG_TOKEN_FILE still winning. The installer writes the
    # token into the environment and never the path, so the file form was
    # discoverable only from the source.
    telegram_token_file: str = ""
    # WHERE THE SANDBOX LAUNCHER COMES FROM (#187): limits.sandbox_launcher in
    # the config, with STICK_SANDBOX_LAUNCHER still winning. That was env-only,
    # so the security-relevant choice on a box where the sandbox is required
    # was reachable only by someone who already knew the variable's name.
    sandbox_launcher: str = ""
    max_workers: int = 4     # subagent-pool survey: default cap 4; 0 = no cap
    pace_start_rpm: int = 20     # calls/min a provider with no rpm set starts at
    pace_floor_rpm: int = 2      # a 429 never pushes the learned pace below this
    pace_down: float = 0.5       # multiply the pace by this after a 429
    pace_down_gap_s: int = 30     # at most one cut per this many seconds
    pace_up: float = 1.25        # ease up by this after a success streak
    pace_ok_streak: int = 10     # successes in a row before easing up
    hedge_delay_s: float = 5.0   # front hedge: second provider joins after
                                 # this many seconds of first-byte silence
    rpm_per_worker: int = 6      # capped pools: auto-scale = learned rpm // this
    workers_max: int = 8     # hard cap for NIM-pool auto-scale (rpm_total // 6)
    front_max_steps: int = 8
    worker_max_steps: int = 25
    history_messages: int = 60
    roll_every: int = 30           # new messages past the window before a re-summary
    summary_cap: int = 2500        # chars of running summary kept in every prompt
    dream_max_add: int = 5
    dream_max_drop: int = 5
    dream_max_fact: int = 240
    constraints_max: int = 50
    memfile_versions: int = 30
    recall_limit: int = 8
    embed_model_path: str = ""     # the semantic recall lane's ONNX dir;
                                   # empty = discovery (STICK_EMBED_MODEL,
                                   # the data dir, ~/.local/share)
    nightly_hour: int = 3          # local hour the nightly prune + dream run; -1 = never
    nightly_catch_up: bool = True  # also run later in the day if that hour was missed (app was off)
    nightly_dream: bool = True     # the memory dream pass inside the nightly run
    probe_enabled: bool = True     # weekly paraphrase recall probe (one model call a week)
    probe_facts: int = 8
    probe_min_rate: float = 0.6    # below this hit rate the probe flags embeddings as worth revisiting
    import_batch_messages: int = 150   # chat lines per model call in a history import
    import_batch_chars: int = 12000    # and at most this many characters per call
    # --- web search chain (keyless / self-hosted only, no keys ever) ---
    web_search_chain: list = None          # provider order; default ["ddgs","searxng"]
    # (None means the default; the search module resolves it)
    web_search_ddgs_enabled: bool = True
    web_search_ddgs_backoff_s: float = 5.0  # base backoff after a ddgs failure (exp)
    web_search_ddgs_max_wait_s: float = 20.0  # cap on sleeping for a hot backoff
    web_search_ddgs_retry_variants: int = 2   # query rephrasings tried per search
    web_search_keenable_url: str = "https://api.keenable.ai/v1/search/public"  # keyless fallback
    web_search_searxng_url: str = ""          # self-hosted slot; off until a bigger box
    web_search_cache_ttl_s: int = 1800        # query cache TTL (15-60 min range)
    fetch_extract_chars: int = 15000          # page-read extract budget (75% head/25% tail)
    fetch_cache_ttl_s: int = 300              # web_fetch page cache TTL; 0 = off (12-19)
    web_search_cooldown_s: int = 300          # provider cooldown after a failure
    web_search_budget_s: float = 9.0          # per-call network budget
    web_search_results_max: int = 6
    # --- web research (stick/research.py): several searches, pages read ---
    research_queries_max: int = 3       # searches one research call may make
    research_pages_max: int = 4         # pages it opens
    research_chars_per_page: int = 3000  # excerpt budget for one page
    research_chars_total: int = 12000   # excerpt budget for the whole call
    research_concurrency: int = 3       # pages read at once
    research_timeout_s: float = 20.0    # per page, whole call
    import_pace_s: float = 2.0         # minimum gap between batches (on top of provider pacing)
    import_retries: int = 3            # tries per batch before the import pauses
    import_facts_per_batch: int = 8
    import_max_facts: int = 2000       # most facts one import may add
    import_keep_raw: bool = False      # keep the staged chat lines after the import
    import_auto_resume: bool = True    # continue a running import after a restart
    import_date_order: str = "dmy"     # when a chat's dates are ambiguous: dmy or mdy
    import_timezone: str = ""          # IANA zone the export's times are in; empty = server local
    nightly_poll_s: int = 1800     # legacy, kept for config compatibility
    jobs_poll_s: int = 60          # the one scheduler poll loop's cadence
    shell_timeout: int = 120
    shell_sandbox: bool = True         # bubblewrap when the host allows it
    # ROW 49, WIRED AND ON (12-17): on a box with no sandbox and no drop, a
    # shell command that names an off-limits place, wants the network, dumps
    # the environment or cannot be read is refused instead of run as the
    # daemon. It was written inert behind a False default and called by
    # nothing, which is why the row could not be scored closed. This is a
    # floor, not a blanket: an ordinary command still runs, with the note.
    # limits.unconfined_refuse: false is the way out for a development box.
    unconfined_refuse: bool = True
    # ONE SWITCH (main 12-16): the sandbox is required when the environment
    # says so, and the environment is what systemd loads and what the installer
    # writes. The YAML key is read only as a fallback for a box with no env.
    shell_sandbox_required: bool = False  # see load(): STICK_REQUIRE_SANDBOX
                                       # PROVEN sandbox, never unconfined
    shell_mem_mb: int = 256            # RLIMIT_AS per command; keep well under
                                       # the host's RAM so one job's shell can
                                       # never OOM the box (Nano 512: 96-128)
    shell_env_pass: tuple = ()         # extra env names a command may see
    shell_network_unsandboxed: bool = False  # true = a network command may run
                                       # on a box with no proven sandbox; off
                                       # means it is refused (stick/egress.py)
    code_exec_network: bool = False    # true = execute_code may reach the
                                       # network without a web toolset grant
    code_exec_nproc: int = 64          # RLIMIT_NPROC for one code run: a fork
                                       # bomb hits this and stops
    browser_contexts_max: int = 0      # 0 = derive from host RAM (measured:
                                       # ~230 MB idle + ~180 MB/context, 700 MB
                                       # reserved); explicit >0 caps it. 0
                                       # effective = no browser (the Nano)
    worker_process_mode: str = "auto"  # auto/off/on: a job runs as its own
                                       # subprocess (cwd = its scratch, scrubbed
                                       # env, own session + rlimits, pgroup kill
                                       # on timeout). auto = on at >= ~1.5 GB
                                       # RAM, off on the Nano (512 MB)
    # THE CEILING THE WORKER ACTUALLY HAS (issue #300). Resident memory, not
    # address space: an RLIMIT_AS cap is added only where this interpreter can
    # start under it, and on Termux/bionic a 384 MB cap aborted every worker
    # before it ran a line. The number here is enforced by the worker watching
    # its own RSS; `solus doctor` says which of the two ceilings this box has.
    worker_mem_mb: int = 384
    reminder_poll: int = 20
    timezone: str = "Asia/Calcutta"
    # the free image provider's per-network slot, in seconds: image_generate
    # spaces a multi-image request by this. The provider's number, not ours.
    image_slot_s: float = 45.0
    asr: Provider | None = None
    asr_engine: str = ""           # "" = a key uploads, else local; "local"
                                   # reads the note on this box (asr.py)
    asr_local_dir: str = ""        # offline model folder; "" = <data>/asr
    tts: Provider | None = None    # optional keyed /audio/speech (survey 8)
    voice_local_dir: str = ""      # local voice model folder; "" = <data>/tts
    voice_style: int = 0           # which of the model's speakers to use
    voice_speed: float = 1.0       # 1.0 is the model's own pace
    # A long voice reply is spoken in pieces, sent as they are made (#151).
    # Neither number decides for him: both are his to set, and 0 on
    # speech_max_notes means every piece is spoken.
    speech_chunk_chars: int = 300  # characters per spoken piece; a reply that
                                   # fits in one piece is one voice note
    speech_max_notes: int = 6      # pieces spoken before the rest goes as text
    asr_language: str = ""         # BCP-47 hint sent with a voice note
    asr_prompt: str = ""           # "" = the built-in Hinglish hint
    voice_max_mb: int = 25         # a bigger voice note is refused before upload
    voice_max_seconds: int = 900   # and one longer than this
    heartbeat_minutes: int = 0  # 0 = off; periodic self-review, speaks only if useful
    selfmon_minutes: int = 10  # 0 = off; watches the box's own health and
    # speaks only when the answer changes (no model call, no network)
    mem_pause_percent: int = 85  # hold new work back at this percent of the
    # box's own memory limit (mempressure.py)
    mem_resume_percent: int = 70  # and resume under this one
    key_setaside_after: int = 3  # a key that keeps being rate limited is
    # set aside rather than retried forever (llm.py)
    disk_warn_percent: int = 85  # the disk warning he sets: percent of the
    # filesystem in use before the box says anything (diskguard.py)
    budget_minutes: int = 360  # 0 = off; how often the stores are held to
    # their bounds (budget.py); counting is cheap, deleting only happens
    # when a store is over
    album_debounce: float = 1.5  # merge window for photo albums
    loop_guard: bool = False  # debug: warn when DB work runs
    # on the event loop (spec F); never blocks, tests assert on it
    burst_debounce: float = 5.0  # merge window for rapid texts; a
    # 4000+ char paste stretches it a little (see agent._burst_wait)
    ack_delay_s: float = 4.0     # how long the start line waits before it is
    # sent, so a task that answers quickly costs ONE message (the answer) and
    # not two. A task still running when this fires gets its start line, in
    # the same words (main 12-17).
    front_reasoning_default: str = "none"  # effort a FRONT turn sends when
    # no reasoning_level is set and the provider lists it: nemotron thinks by
    # default and that cost 25.3s per non-light front call against 0.6s with
    # "none" (measured live 12-15, same prompt, same provider, same tool
    # decision). "" keeps the provider default; a per-chat reasoning_level
    # still wins.
    chain_hold: float = 14.0     # extra wait when a burst still reads as
    # an unfinished thought (his chains run 2-10s per fragment)
    chain_max_hold: float = 90.0  # most time one chain may be held before
    # it is answered as it stands
    burst_max_items: int = 8      # most fragments one merged turn takes
    # (discord.js MessageCollector's `max`): a longer trickle splits into
    # turns instead of growing into one giant prompt. 0 disables the cap.
    burst_max_wait: float = 30.0  # hard cap on one merged batch, counted
    # from its first fragment (discord.js MessageCollector's `time`): a
    # sender typing faster than burst_debounce never leaves a gap for the
    # window to expire, and without this the turn waited until they
    # stopped. 0 disables the cap.
    front_timeout: int = 240     # hard cap on one chat turn, seconds
    topic_gap_hours: float = 6.0  # a silence this long starts a new topic in
    # the one continuous chat (agent._idle_topic_mark): the marker /new used to
    # write, with nothing typed. 0 turns it off. Six hours is the day's shape -
    # the gap between an evening and the next morning is a new subject, a gap
    # inside one working stretch is the same one. The shape is taken from
    # Hermes Agent's idle compaction (v1.0.0, MIT), which folds an idle chat
    # after a set silence; no code is copied, so PROVENANCE carries no line.
    loop_lag_seconds: float = 10  # heartbeat staleness that dumps stacks
    brief_enabled: bool = True   # one short daily brief from real rows
    brief_hour: int = 8          # local hour it goes out (quiet hours win)
    brief_minute: int = 0
    quiet_start: int = 23        # local hour; proactive messages hold until
    quiet_end: int = 7           # quiet_end (heartbeat only, never reminders)
    worker_timeout: int = 1800   # hard cap on one task, seconds
    llm_max_concurrent: int = 0  # in-flight model calls; 0 = no cap (the learned pace guards the rate)
    app_api: bool = False        # serve the app interface on loopback
    # --- agent-to-agent requests (stick/a2a.py, row 79): OFF unless
    # a2a.enabled is true, and even then only peers pinned in a2a.peers
    # ({name, pin}, pin = sha256 of the peer's key) get past the door ---
    a2a_enabled: bool = False
    a2a_peers: list = field(default_factory=list)
    # --- key gateway (stick/gateway.py): the one owner of the model keys ---
    gateway_enabled: bool = False   # serve the OpenAI-compatible key pool
    gateway_host: str = "127.0.0.1"
    gateway_port: int = 8788
    gateway_token_env: str = "STICK_GATEWAY_TOKEN"  # optional bearer for instances
    gateway_probe: bool = True      # ask each key which models it can call at start
    gateway_account_rpm: int = 40   # published per-ACCOUNT ceiling (not per key)
    gateway_account_rpd: int = 10000
    net_allow: list = None       # domain allow list (empty: any public host)
    net_deny: list = None        # domain deny list (wins over allow)
    deny_paths: list = None      # places no tool may touch (stick/deny.py);
                                 # ~/.ssh, the data folder, its databases and
                                 # the secrets store are always denied
    app_port: int = 8787
    #: the read-only page over the app API's own routes (row 110). Off by
    #: default; loopback only, the API refuses to start it on another bind.
    app_dashboard: bool = False
    #: his own mailbox over IMAP/SMTP (stick/mail.py). The credential is NOT
    #: here: `secret` names a vault item, read when mail is used.
    mailbox: dict = None
    #: HIS HOME HUB (row 81, stick/home.py): one HTTP API behind a token, in
    #: Home Assistant's shape. OFF BY DEFAULT and with no default endpoint:
    #: an empty base URL or token env var means the home tools are not
    #: offered at all. The token is NOT here - token_env names the
    #: environment variable that holds it. home_entities is the whole of what
    #: the tools may touch: nothing is discovered from the hub.
    home_base_url: str = ""
    home_token_env: str = ""
    home_entities: list = field(default_factory=list)
    approval_mode: str = "smart"   # smart | manual | off (stick/risk.py)
    public_base_url: str = ""     # https origin a one-time consent link is
                                  # built on; empty = in-chat answers only
    consent_ttl_minutes: int = 15  # how long an unanswered gate stays open
    browser_enabled: bool = False
    browser_backend: str = "auto"      # auto | app | cdp
    browser_bridge: str = ""           # host:port of the app WebView
    phone_enabled: bool = False
    # his Google surfaces (stick/gmail.py, gcal.py, gdrive.py, gdocs.py). On
    # by default: with no Google credential the tools answer with the setup
    # steps, which is more use than "I cannot", and a worker only carries the
    # schemas once the credential is there (agent.py).
    mail_enabled: bool = True
    calendar_enabled: bool = True
    drive_enabled: bool = True
    docs_enabled: bool = True
    # which embedder the document vector half uses (stick/index.py). Empty =
    # off: answers come from the word index exactly as before, and nothing is
    # embedded. A name this build does not know is said out loud rather than
    # silently replaced with the local trigram embedder.
    doc_vectors_embedder: str = ""
    deployment: str = ""         # where this runs, as a provisioned fact
    mcp_config: str = ""        # path to mcp.json (default <data>/mcp.json)
    shell_enabled: bool = True   # services toggles written by the app
    # WHAT NO TOOL MAY DO (row 57): tool-name globs from tools.policy.deny.
    # Deny only - see the note above tools.set_deny_policy.
    tools_deny: list = field(default_factory=list)
    # PLUGINS (row 75): the names under plugins.enabled. Empty means nothing
    # is imported, whatever sits in <data>/plugins - a file on disk is not a
    # plugin that is on (stick/plugins.py).
    plugins_enabled: list = field(default_factory=list)
    auto_memory: bool = True     # index durable facts from his messages
    # mark the stable prefix (system prompt and tools) as cacheable on the
    # providers that bill prompt caching. Off means no cache_control field
    # is sent anywhere, which is what a provider that rejects the field wants
    prompt_cache: bool = True
    # OTLP collector base URL for traces (telemetry.otlp_endpoint). Empty =
    # off: no span is built, nothing is buffered, nothing is posted
    telemetry_otlp_endpoint: str = ""
    # talk to Anthropic's own Messages API instead of its OpenAI-compatible
    # route. Off by default: the compatible route is the one in use today,
    # and a native path that turned out wrong would cost him every turn.
    # With it on, a failed native call falls back to the compatible route
    # once and the provider is not tried natively again in this process
    anthropic_native: bool = False
    # Gemini's own generateContent API for generativelanguage.googleapis.com
    # routes, off by default like the Anthropic one: the OpenAI-compatible
    # endpoint works until he holds a native key (row 87)
    gemini_native: bool = False
    # MCP SERVER MODE (row 64): another MCP client on this box may call a
    # NAMED few of his tools. Off by default, and off means no listener at
    # all, not one that refuses. On, it binds a loopback address only (a
    # 0.0.0.0 here is how a single-owner box becomes a public one by typo),
    # offers only the tools named in mcp_server_tools, judges every call with
    # a chat turn's own context, and a client he has not approved gets his
    # approval card before any result (stick/mcp_server.py)
    mcp_server: bool = False
    mcp_server_host: str = "127.0.0.1"
    mcp_server_port: int = 8791
    mcp_server_tools: list = field(default_factory=list)

    def validate(self) -> None:
        """Fail fast on config that would break at runtime."""
        problems = []
        if not self.providers:
            problems.append("no providers configured")
        for p in self.providers:
            if not p.base_url.startswith(("http://", "https://")):
                problems.append(f"provider {p.name}: bad base_url")
            for fld in ("price_in", "price_out"):
                v = getattr(p, fld)
                if isinstance(v, bool) or not isinstance(v, (int, float)) \
                        or v != v or v in (float("inf"), float("-inf")) \
                        or v < 0:
                    problems.append(f"provider {p.name}: {fld} must be a "
                                    "finite number, 0 or more")
            if p.cooldown_429 < 1 or p.timeout < 5:
                problems.append(f"provider {p.name}: cooldown/timeout too small")
        for name, v in (("front_timeout", self.front_timeout),
                        ("worker_timeout", self.worker_timeout),
                        ("shell_timeout", self.shell_timeout)):
            if v < 10:
                problems.append(f"{name} must be >= 10s")
        if not (0 <= self.quiet_start <= 23 and 0 <= self.quiet_end <= 23):
            problems.append("quiet_start/quiet_end must be hours 0-23")
        if not (0 < self.pace_down < 1 and self.pace_up > 1
                and self.pace_floor_rpm >= 1 and self.pace_start_rpm >= 1
                and self.pace_ok_streak >= 1 and self.rpm_per_worker >= 1
                and self.pace_down_gap_s >= 0 and self.hedge_delay_s >= 0):
            problems.append("pace settings: 0 < pace_down < 1 < pace_up, "
                            "start/floor/streak/rpm_per_worker >= 1")
        if not -1 <= self.nightly_hour <= 23:
            problems.append("memory.nightly_hour must be -1 (never) or 0-23")
        if not (1 <= self.probe_facts <= 50 and 0 <= self.probe_min_rate <= 1):
            problems.append("memory.probe_facts 1-50, probe_min_rate 0-1")
        if not (1 <= self.import_batch_messages <= 1000
                and 1000 <= self.import_batch_chars <= 60000
                and self.import_pace_s >= 0 and self.import_retries >= 1
                and 1 <= self.import_facts_per_batch <= 30
                and self.import_max_facts >= 0
                and self.import_date_order in ("dmy", "mdy")):
            problems.append(
                "import: batch_messages 1-1000, batch_chars 1000-60000, "
                "pace_s >= 0, retries >= 1, facts_per_batch 1-30, "
                "max_facts >= 0, date_order dmy or mdy")
        if self.jobs_poll_s < 5:
            problems.append("jobs_poll_s must be >= 5")
        for name, lo in (("roll_every", 1), ("summary_cap", 300),
                         ("dream_max_add", 0), ("dream_max_drop", 0),
                         ("dream_max_fact", 20), ("constraints_max", 1),
                         ("memfile_versions", 1), ("recall_limit", 1)):
            if getattr(self, name) < lo:
                problems.append(f"memory.{name} must be >= {lo}")

        if self.max_workers < 0:
            problems.append("max_workers must be >= 0 (0 = no cap)")
        if self.llm_max_concurrent < 0:
            problems.append("llm_max_concurrent must be >= 0 (0 = no cap)")
        if self.burst_debounce < 0 or self.album_debounce < 0 \
                or self.chain_hold < 0 or self.chain_max_hold < 0 \
                or self.burst_max_wait < 0 or self.burst_max_items < 0:
            problems.append("debounce windows must be >= 0")
        if self.topic_gap_hours < 0:
            problems.append("topic_gap_hours must be >= 0 (0 = no idle "
                            "topic marker)")
        if self.heartbeat_minutes < 0:
            problems.append("heartbeat_minutes must be >= 0")
        if self.selfmon_minutes < 0:
            problems.append("selfmon_minutes must be >= 0")
        if self.budget_minutes < 0:
            problems.append("budget_minutes must be >= 0")
        if not (50 <= self.mem_pause_percent <= 99) \
                or not (20 <= self.mem_resume_percent < self.mem_pause_percent):
            problems.append("mem_pause_percent 50-99 and mem_resume_percent "
                            "below it")
        if not (50 <= self.disk_warn_percent <= 99):
            problems.append("disk_warn_percent must be 50-99")
        if self.telegram_unknown_senders not in ("silent", "pair"):
            problems.append("telegram.unknown_senders is silent or pair")
        if self.whatsapp_on:
            if not (0 < int(self.whatsapp_port) < 65536):
                problems.append("whatsapp.port must be 1-65535")
            if not str(self.whatsapp_path).startswith("/"):
                problems.append("whatsapp.path must start with /")
            if self.whatsapp_host not in ("127.0.0.1", "localhost", "::1"):
                # the webhook is the one inbound surface: a TLS proxy in
                # front of loopback is the shape the deploy doc describes
                problems.append("whatsapp.host must be loopback (a TLS proxy "
                                "or tunnel publishes it)")
        if self.userbot_session:
            why = self.userbot_session_problem()
            if why:
                problems.append(why)
        if not self.allowed_users and not self.app_api \
                and not self.telegram_on and not self.whatsapp_on:
            problems.append("no front door: set a Telegram token and "
                            "allowed_users, or turn on services.app_api, "
                            "or whatsapp.enabled")
        if self.mcp_server:
            # read only when the mode is on: off, the module is not imported
            from . import mcp_server as _mcp_srv
            _why = _mcp_srv.bind_problem(self.mcp_server_host)
            if _why:
                problems.append(_why)
        if problems:
            raise ValueError("bad config: " + "; ".join(problems))

    def apply_tuning(self) -> None:
        """Push the memory knobs into the modules that read them."""
        from . import dream, memfiles
        from .store import Store
        dream.MAX_ADD = self.dream_max_add
        dream.MAX_DROP = self.dream_max_drop
        dream.MAX_FACT = self.dream_max_fact
        memfiles.KEEP_VERSIONS = self.memfile_versions
        Store.MAX_CONSTRAINTS = self.constraints_max
        Store.RECALL_LIMIT = self.recall_limit

    def unkeyed(self) -> list[Provider]:
        """Enabled providers that will be skipped at call time: no key."""
        return [p for p in self.providers
                if p.enabled and not p.api_key() and not p.keyless]

    def any_usable(self) -> bool:
        return any(p.enabled and (p.api_key() or p.keyless)
                   for p in self.providers)

    @property
    def telegram_enabled(self) -> bool:
        """Telegram runs only when telegram.enabled is true (or
        STICK_TG_ENABLED) and a bot token is set. Allowed ids are
        optional: with none, the owner links their account by pairing
        code. Otherwise Stick is app-only (needs services.app_api)."""
        return bool(self.telegram_on and self.telegram_token)

    @property
    def userbot_session_path(self) -> str:
        """The userbot's session file, absolute, or "" when there is none or
        it is not one it may use (see userbot_session_problem)."""
        if not self.userbot_session or self.userbot_session_problem():
            return ""
        return os.path.realpath(os.path.join(self.data_dir,
                                             self.userbot_session))

    def userbot_session_problem(self) -> str:
        """Why the configured userbot session path is refused, or "".

        It has to sit under the data dir, and it can never be the bot's
        token file or the bot's onboarding file: the userbot is a second
        identity, and sharing a file with the bot is how the two would mix."""
        data = os.path.realpath(self.data_dir)
        p = os.path.realpath(os.path.join(data, self.userbot_session))
        if os.path.commonpath([data, p]) != data or p == data:
            return "userbot.session must be a file under the data dir"
        bot_files = {os.path.realpath(os.path.join(data, n))
                     for n in ("telegram_token", "telegram.json",
                               "stick.db", "stick.db-wal", "stick.db-shm")}
        env_file = (self.telegram_token_file
                    or os.environ.get("STICK_TG_TOKEN_FILE", "")).strip()
        if env_file:
            bot_files.add(os.path.realpath(env_file))
        if p in bot_files:
            return "userbot.session must not be the bot token's file"
        # a hard link has its own name and no symlink for realpath to follow:
        # compare the files themselves
        for f in bot_files:
            try:
                if os.path.samefile(p, f):
                    return "userbot.session must not be the bot token's file"
            except OSError:
                continue
        # both user-session libraries name their file *.session; the suffix
        # also keeps it off every file Stick itself keeps in the data dir
        if not p.endswith(".session"):
            return "userbot.session must be a *.session file"
        return ""

    @property
    def telegram_token(self) -> str:
        """The BotFather token, from the environment first (systemd's
        EnvironmentFile), else the app's own secret store: data/telegram.json
        written by onboarding, or a 0600 token file. Never from the repo,
        never from config.yaml."""
        v = (os.environ.get(self.telegram_token_env) or "").strip()
        if v:
            return v
        _file = (self.telegram_token_file
                 or os.environ.get("STICK_TG_TOKEN_FILE", "").strip())
        for path in (_file,
                     os.path.join(self.data_dir, "telegram_token")):
            if not path:
                continue
            try:
                with open(path) as f:
                    t = f.read().strip()
                if t:
                    return t
            except OSError:
                continue
        return ""


def _tg_users(tg: dict) -> list[int]:
    """Allowed ids from the file plus STICK_TG_ALLOWED_USERS (csv). Both
    are optional now: people can also be approved by pairing code."""
    ids = [int(u) for u in tg.get("allowed_users", [])]
    for part in os.environ.get("STICK_TG_ALLOWED_USERS", "").split(","):
        part = part.strip()
        if part.isdigit() and int(part) not in ids:
            ids.append(int(part))
    return ids


def _proc_mode(v) -> str:
    # yaml parses an unquoted `on`/`off` as a bool: map it back so
    # worker_process_mode: off is honored instead of falling to auto
    if v is True:
        return "on"
    if v is False:
        return "off"
    return str(v).lower()


def _deny_globs(tools_section) -> list:
    """tools.policy.deny, read defensively: a config with `tools:` holding
    something other than a mapping is a typo, and a typo must not stop the
    app booting (before this key was read, such a file was ignored)."""
    if not isinstance(tools_section, dict):
        return []
    policy = tools_section.get("policy")
    deny = policy.get("deny") if isinstance(policy, dict) else None
    if isinstance(deny, str):
        deny = [deny]
    return [str(p).strip() for p in (deny or []) if str(p).strip()]


def _plugin_names(section) -> list:
    """plugins.enabled, read defensively like tools.policy.deny: anything but
    a mapping with a list (or one name) under enabled is no plugins at all,
    never a guess at which file he meant."""
    if not isinstance(section, dict):
        return []
    names = section.get("enabled")
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, list):
        return []
    return [str(n).strip() for n in names if str(n).strip()]


def _new_names(v):
    """A config from before 12-22 names SOLUS_* settings; read them as STICK_*.

    The project was called solus until then. The installer rewrites the file
    when it moves an old install; a config it never touched (a checkout run by
    hand, the app's JSON) still names token_env: SOLUS_TG_TOKEN and the like,
    and those settings now live under STICK_* (stick.carry_old_env)."""
    if isinstance(v, dict):
        return {(k.replace("SOLUS_", "STICK_", 1) if isinstance(k, str)
                 and k.startswith("SOLUS_") else k): _new_names(x)
                for k, x in v.items()}
    if isinstance(v, list):
        return [_new_names(x) for x in v]
    if isinstance(v, str) and v.startswith("SOLUS_"):
        return "STICK_" + v[len("SOLUS_"):]
    return v


def load(path: str) -> Config:
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    if path.endswith(".json") or text.lstrip().startswith("{"):
        # the Android app writes JSON; no YAML library needed on-device
        raw = json.loads(text)
    else:
        import yaml
        raw = yaml.safe_load(text)
    raw = _new_names(raw)
    # JSON config may carry secrets as an "env" map (the app stores them);
    # they go to the process environment, never into logs
    for k, v in (raw.get("env") or {}).items():
        if isinstance(v, str) and v:
            # A SECRET THE APP CARRIES IS STILL A SECRET (main 12-16): these
            # went into the environment unregistered, so anything that echoed
            # one printed it in the clear.
            #
            # AND THE REGISTRATION COMES FIRST, UNGUARDED (main 12-16). This
            # was wrapped in `except Exception: pass`, which is a fail-open
            # swallow inside the one block whose whole job is to keep secrets
            # out of the open: if registering failed, the value still went
            # into the environment and nothing said so. So a failure here
            # stops the load with the value unset - a secret that is in the
            # open and unknown to the redactor is the one outcome that must
            # not happen - and the boot says why instead of continuing
            # quietly.
            from . import redact
            redact.register_secret(v)
            if not os.environ.get(k):
                os.environ[k] = v

    try:                               # keys the app saved on its API keys screen
        from . import providerenv
        # the config's own providers name their key env vars, and those names
        # are not in the catalog, so they are passed in rather than guessed
        _envs = [p.get("api_key_env") for p in (raw.get("providers") or [])
                 if isinstance(p, dict) and p.get("api_key_env")]
        providerenv.ProviderEnv(
            (raw.get("paths") or {}).get("data", "./data"),
            extra_names=_envs).load_into_env()
        from . import carry_old_env      # a key saved under its SOLUS_ name
        carry_old_env()
    except ImportError:
        # only a missing module is survivable here: anything else means keys
        # were not registered, and swallowing that is the same fail-open
        # swallow as the block above
        raise
    tg = dict(raw.get("telegram") or {})   # optional: app-only mode has none
    try:                               # a bot the app paired (onboarding)
        from . import onboarding
        saved = onboarding.load_saved(
            (raw.get("paths") or {}).get("data", "./data"))
        if saved:
            if not os.environ.get(tg.get("token_env", "STICK_TG_TOKEN")):
                os.environ[tg.get("token_env", "STICK_TG_TOKEN")] = saved["token"]
            tg["enabled"] = bool(saved.get("enabled", True))
            tg["allowed_users"] = sorted(set(
                [int(u) for u in tg.get("allowed_users", [])]
                + [int(u) for u in saved.get("allowed_users", [])]))
    except Exception:
        pass
    providers = expand_provider_keys(raw["providers"])
    limits = raw.get("limits", {})
    memsec = raw.get("memory", {}) or {}
    websec = raw.get("web_search") or {}
    res = raw.get("research") or {}
    imp = raw.get("import", {}) or {}
    paths = raw.get("paths", {})

    wa = dict(raw.get("whatsapp") or {})
    ub = dict(raw.get("userbot") or {})
    cfg = Config(
        userbot_on=ub.get("enabled", False) is True,
        userbot_session=str(ub.get("session") or ""),
        telegram_token_file=str(tg.get("token_file", "") or ""),
        sandbox_launcher=str(limits.get("sandbox_launcher", "") or ""),
        telegram_token_env=tg.get("token_env", "STICK_TG_TOKEN"),
        whatsapp_on=(wa.get("enabled", False) is True
                     or os.environ.get("STICK_WA_ENABLED", "").lower()
                     in ("1", "true", "yes")),
        whatsapp_allowed=[str(n) for n in (wa.get("allowed_numbers") or [])],
        whatsapp_host=str(wa.get("host", "127.0.0.1")),
        whatsapp_port=int(wa.get("port", 8790)),
        whatsapp_path=str(wa.get("path", "/webhook") or "/webhook"),
        hook_host=str((raw.get("hook") or {}).get("host", "127.0.0.1")
                      or "127.0.0.1"),
        hook_port=int((raw.get("hook") or {}).get("port", 8791) or 8791),
        allowed_users=_tg_users(tg),
        telegram_on=(tg.get("enabled", False) is True
                     or os.environ.get("STICK_TG_ENABLED", "").lower()
                     in ("1", "true", "yes")),
        telegram_unknown_senders=str(
            tg.get("unknown_senders", "silent")).strip().lower(),
        providers=providers,
        # absolute: a worker subprocess runs with cwd = the job scratch,
        # so a relative data dir would re-resolve against the scratch and
        # double it (live 12-09: out/w1/w1/rootfs)
        data_dir=os.path.abspath(paths.get("data", "./data")),
        max_workers=int(limits.get("workers", 4)),
        workers_max=int(limits.get("workers_max", 8)),
        pace_start_rpm=int(limits.get("pace_start_rpm", 20)),
        pace_floor_rpm=int(limits.get("pace_floor_rpm", 2)),
        pace_down=float(limits.get("pace_down", 0.5)),
        pace_up=float(limits.get("pace_up", 1.25)),
        pace_down_gap_s=int(limits.get("pace_down_gap_s", 30)),
        pace_ok_streak=int(limits.get("pace_ok_streak", 10)),
        hedge_delay_s=float(limits.get("hedge_delay_s", 5)),
        rpm_per_worker=int(limits.get("rpm_per_worker", 6)),
        front_max_steps=int(limits.get("front_max_steps", 8)),
        worker_max_steps=int(limits.get("worker_max_steps", 25)),
        history_messages=int(limits.get("history", 60)),
        roll_every=int(memsec.get("roll_every", 30)),
        summary_cap=int(memsec.get("summary_cap", 2500)),
        dream_max_add=int(memsec.get("dream_max_add", 5)),
        dream_max_drop=int(memsec.get("dream_max_drop", 5)),
        dream_max_fact=int(memsec.get("dream_max_fact", 240)),
        constraints_max=int(memsec.get("constraints_max", 50)),
        memfile_versions=int(memsec.get("memfile_versions", 30)),
        recall_limit=int(memsec.get("recall_limit", 8)),
        embed_model_path=str(memsec.get("embed_model_path", "") or ""),
        nightly_hour=int(memsec.get("nightly_hour", 3)),
        nightly_catch_up=bool(memsec.get("nightly_catch_up", True)),
        web_search_chain=websec.get("chain"),
        web_search_ddgs_enabled=bool(websec.get("ddgs_enabled", True)),
        web_search_ddgs_backoff_s=float(websec.get("ddgs_backoff_s", 5.0)),
        web_search_ddgs_max_wait_s=float(websec.get("ddgs_max_wait_s", 20.0)),
        web_search_ddgs_retry_variants=int(websec.get("ddgs_retry_variants", 2)),
        web_search_keenable_url=str(websec.get("keenable_url", "https://api.keenable.ai/v1/search/public")),
        web_search_searxng_url=str(websec.get("searxng_url", "")),
        web_search_cache_ttl_s=int(websec.get("cache_ttl_s", 1800)),
        fetch_extract_chars=int((raw.get("tools") or {}).get("fetch_extract_chars", 15000)),
        fetch_cache_ttl_s=int((raw.get("tools") or {}).get("fetch_cache_ttl_s", 300)),
        web_search_cooldown_s=int(websec.get("cooldown_s", 300)),
        web_search_budget_s=float(websec.get("budget_s", 9.0)),
        web_search_results_max=int(websec.get("results_max", 6)),
        research_queries_max=int(res.get("queries_max", 3)),
        research_pages_max=int(res.get("pages_max", 4)),
        research_chars_per_page=int(res.get("chars_per_page", 3000)),
        research_chars_total=int(res.get("chars_total", 12000)),
        research_concurrency=int(res.get("concurrency", 3)),
        research_timeout_s=float(res.get("timeout_s", 20.0)),
        nightly_dream=bool(memsec.get("nightly_dream", True)),
        nightly_poll_s=int(memsec.get("nightly_poll_s", 1800)),
        jobs_poll_s=int(raw.get("jobs_poll_s", 60)),
        import_batch_messages=int(imp.get("batch_messages", 150)),
        import_batch_chars=int(imp.get("batch_chars", 12000)),
        import_pace_s=float(imp.get("pace_s", 2.0)),
        import_retries=int(imp.get("retries", 3)),
        import_facts_per_batch=int(imp.get("facts_per_batch", 8)),
        import_max_facts=int(imp.get("max_facts", 2000)),
        import_keep_raw=bool(imp.get("keep_raw", False)),
        import_auto_resume=bool(imp.get("auto_resume", True)),
        import_date_order=str(imp.get("date_order", "dmy")),
        import_timezone=str(imp.get("timezone", "")),
        probe_enabled=bool(memsec.get("probe_enabled", True)),
        probe_facts=int(memsec.get("probe_facts", 8)),
        probe_min_rate=float(memsec.get("probe_min_rate", 0.6)),
        shell_timeout=int(limits.get("shell_timeout", 120)),
        shell_sandbox=bool(limits.get("shell_sandbox", True)),
        unconfined_refuse=bool(limits.get("unconfined_refuse", True)),
        shell_sandbox_required=bool(limits.get("shell_sandbox_required", False)),
        shell_mem_mb=int(limits.get("shell_mem_mb", 256)),
        shell_env_pass=tuple(limits.get("shell_env_pass") or ()),
        shell_network_unsandboxed=bool(
            limits.get("shell_network_unsandboxed", False)),
        code_exec_network=bool(limits.get("code_exec_network", False)),
        code_exec_nproc=int(limits.get("code_exec_nproc", 64)),
        browser_contexts_max=int(limits.get("browser_contexts_max", 0)),
        worker_process_mode=_proc_mode(limits.get("worker_process_mode",
                                                  "auto")),
        worker_mem_mb=int(limits.get("worker_mem_mb", 384)),
        reminder_poll=int(limits.get("reminder_poll", 20)),
        timezone=raw.get("timezone", "Asia/Calcutta"),
        image_slot_s=float(raw.get("image_slot_s", 45.0) or 45.0),
        asr=(Provider(**raw["asr"]) if raw.get("asr") else None),
        asr_engine=str(raw.get("asr_engine") or ""),
        asr_local_dir=str(raw.get("asr_local_dir") or ""),
        tts=(Provider(**raw["tts"]) if raw.get("tts") else None),
        voice_local_dir=str(raw.get("voice_local_dir") or ""),
        voice_style=int(raw.get("voice_style", 0) or 0),
        voice_speed=float(raw.get("voice_speed", 1.0) or 1.0),
        speech_chunk_chars=int(raw.get("speech_chunk_chars", 300)),
        speech_max_notes=int(raw.get("speech_max_notes", 6)),
        asr_language=str(raw.get("asr_language") or ""),
        asr_prompt=str(raw.get("asr_prompt") or ""),
        voice_max_mb=int(raw.get("voice_max_mb", 25)),
        voice_max_seconds=int(raw.get("voice_max_seconds", 900)),
        heartbeat_minutes=int(raw.get("heartbeat_minutes", 0)),
        selfmon_minutes=int(raw.get("selfmon_minutes", 10)),
        budget_minutes=int(raw.get("budget_minutes", 360)),
        disk_warn_percent=int(raw.get("disk_warn_percent", 85)),
        key_setaside_after=int(raw.get("key_setaside_after", 3)),
        mem_pause_percent=int(raw.get("mem_pause_percent", 85)),
        mem_resume_percent=int(raw.get("mem_resume_percent", 70)),
        album_debounce=float(raw.get("album_debounce", 1.5)),
        loop_guard=bool(raw.get("loop_guard", False)),
        burst_debounce=float(raw.get("burst_debounce", 5.0)),
        ack_delay_s=float(raw.get("ack_delay_s", 4.0)),
        chain_hold=float(raw.get("chain_hold", 14.0)),
        front_reasoning_default=str(raw.get("front_reasoning_default", "none")),
        chain_max_hold=float(raw.get("chain_max_hold", 90.0)),
        burst_max_wait=float(raw.get("burst_max_wait", 30.0)),
        burst_max_items=int(raw.get("burst_max_items", 8)),
        front_timeout=int(raw.get("front_timeout", 240)),
        topic_gap_hours=float(raw.get("topic_gap_hours", 6.0)),
        loop_lag_seconds=float(raw.get("loop_lag_seconds", 10)),
        brief_enabled=bool(raw.get("brief_enabled", True)),
        brief_hour=int(raw.get("brief_hour", 8)),
        brief_minute=int(raw.get("brief_minute", 0)),
        quiet_start=int(raw.get("quiet_start", 23)),
        quiet_end=int(raw.get("quiet_end", 7)),
        worker_timeout=int(limits.get("worker_timeout", 1800)),
        llm_max_concurrent=int(limits.get("llm_max_concurrent", 0)),
        auto_memory=bool(raw.get("auto_memory", True)),
        prompt_cache=bool(raw.get("prompt_cache", True)),
        telemetry_otlp_endpoint=str(
            (raw.get("telemetry") or {}).get("otlp_endpoint", "") or ""),
        anthropic_native=bool(raw.get("anthropic_native", False)),
        gemini_native=bool(raw.get("gemini_native", False)),
        mcp_server=bool(raw.get("mcp_server", False)),
        mcp_server_host=str(raw.get("mcp_server_host", "127.0.0.1") or ""),
        mcp_server_port=int(raw.get("mcp_server_port", 8791)),
        mcp_server_tools=[str(t) for t in (raw.get("mcp_server_tools")
                                           or [])],
        net_allow=list((raw.get("net") or {}).get("allow") or []),
        net_deny=list((raw.get("net") or {}).get("deny") or []),
        deny_paths=list((raw.get("paths") or {}).get("deny") or []),
        app_api=bool(raw.get("services", {}).get("app_api", False)),
        a2a_enabled=_flag((raw.get("a2a") or {}).get("enabled", False), False),
        a2a_peers=list((raw.get("a2a") or {}).get("peers") or []),
        gateway_enabled=bool((raw.get("gateway") or {}).get("enabled", False)),
        gateway_host=str((raw.get("gateway") or {}).get("host", "127.0.0.1")),
        gateway_port=int((raw.get("gateway") or {}).get("port", 8788)),
        gateway_token_env=str((raw.get("gateway") or {}).get(
            "token_env", "STICK_GATEWAY_TOKEN")),
        gateway_probe=bool((raw.get("gateway") or {}).get("probe", True)),
        gateway_account_rpm=int((raw.get("gateway") or {}).get(
            "account_rpm", 40)),
        gateway_account_rpd=int((raw.get("gateway") or {}).get(
            "account_rpd", 10000)),
        app_port=int(raw.get("services", {}).get("app_port", 8787)),
        app_dashboard=bool(raw.get("services", {}).get("app_dashboard",
                                                       False)),
        mailbox=dict(raw.get("mailbox") or {}),
        home_base_url=str((raw.get("home") or {}).get("base_url", "")
                          or "").strip().rstrip("/"),
        home_token_env=str((raw.get("home") or {}).get("token_env", "")
                           or "").strip(),
        home_entities=list((raw.get("home") or {}).get("entities") or []),
        approval_mode=(raw.get("approval_mode") if raw.get("approval_mode")
                       in ("smart", "manual", "off") else "smart"),
        public_base_url=str(raw.get("public_base_url", "") or "").rstrip("/"),
        consent_ttl_minutes=int(raw.get("consent_ttl_minutes", 15) or 15),
        mcp_config=str(raw.get("services", {}).get("mcp_config", "")),
        browser_enabled=bool(raw.get("services", {}).get("browser", False)),
        browser_bridge=str(raw.get("services", {}).get(
            "browser_bridge", "")),
        browser_backend=str(raw.get("services", {}).get(
            "browser_backend", "auto")),
        phone_enabled=bool(raw.get("services", {}).get("phone", False)),
        mail_enabled=bool(raw.get("services", {}).get("mail", True)),
        calendar_enabled=bool(raw.get("services", {}).get("calendar", True)),
        drive_enabled=bool(raw.get("services", {}).get("drive", True)),
        docs_enabled=bool(raw.get("services", {}).get("docs", True)),
        doc_vectors_embedder=str(
            raw.get("doc_vectors_embedder", "") or "").strip(),
        deployment=str(raw.get("deployment", "") or ""),
        shell_enabled=bool(raw.get("services", {}).get("shell", True)),
        tools_deny=_deny_globs(raw.get("tools")),
        plugins_enabled=_plugin_names(raw.get("plugins")),
    )
    # the owner's own switches (set from chat, always approved) win over
    # the yaml; read errors leave the yaml values alone
    try:
        with open(os.path.join(cfg.data_dir, "services.json")) as f:
            ov = json.load(f)
        if isinstance(ov, dict):
            for key, attr in (("shell", "shell_enabled"),
                              ("browser", "browser_enabled"),
                              ("phone", "phone_enabled"),
                              ("mail", "mail_enabled"),
                              ("calendar", "calendar_enabled"),
                              ("drive", "drive_enabled"),
                              ("docs", "docs_enabled")):
                if isinstance(ov.get(key), bool):
                    setattr(cfg, attr, ov[key])
    except (OSError, ValueError):
        pass
    # the environment wins over the file: two switches that can disagree is how
    # a box ends up unconfined while looking configured
    _req = str(os.environ.get("STICK_REQUIRE_SANDBOX", "")).strip().lower()
    if _req:
        cfg.shell_sandbox_required = _req in ("1", "true", "yes", "on")
    # the lane's model dir: the yaml key is an override, and the environment
    # wins over the file, as it does for the sandbox switch. The override is
    # process-global, so a load with no key clears one an earlier load set.
    _embed = ("" if os.environ.get("STICK_EMBED_MODEL")
              else (cfg.embed_model_path or ""))
    if _embed or _EMBED_OVERRIDE[0]:
        from . import embedding
        embedding.set_model_dir(_embed or None)
        _EMBED_OVERRIDE[0] = bool(_embed)
    cfg.validate()
    cfg._loaded_from = os.path.abspath(path)   # worker subprocesses reload it
    # THE ENVIRONMENT STILL WINS, AND EVERY READER SEES ONE ANSWER (#187):
    # shellrun and doctor both read STICK_SANDBOX_LAUNCHER, so a config value
    # is published there when the environment does not name one. Writing it in
    # one place beats teaching two modules to read the config for a choice that
    # must not disagree with itself.
    try:
        if cfg.sandbox_launcher and not os.environ.get(
                "STICK_SANDBOX_LAUNCHER"):
            os.environ["STICK_SANDBOX_LAUNCHER"] = cfg.sandbox_launcher
    except Exception:              # noqa: BLE001 - a load never dies here
        pass
    return cfg


def dump_for_worker(cfg: "Config", path: str) -> str:
    """Write the minimal yaml a worker subprocess needs when the running
    config was not loaded from a file (tests, embedded): data dir, the
    provider chain (names, urls, env NAMES - never key values) and the
    worker knobs."""
    lines = ["paths:",
             f"  data: {os.path.abspath(cfg.data_dir)}",
             "telegram:",
             "  enabled: true",
             f"  token_env: {cfg.telegram_token_env}",
             "  allowed_users: [1]",
             "providers:"]
    for p in cfg.providers:
        lines.append(f"  - name: {p.name}")
        lines.append(f"    base_url: {p.base_url}")
        lines.append(f"    api_key_env: {p.api_key_env}")
        lines.append(f"    model: {p.model}")
        if p.max_tokens:
            lines.append(f"    max_tokens: {p.max_tokens}")
        if p.rpm:
            lines.append(f"    rpm: {p.rpm}")
        if p.account:
            lines.append(f"    account: {p.account}")
        if not p.enabled:
            lines.append("    enabled: false")
    lines += ["limits:",
              f"  worker_max_steps: {cfg.worker_max_steps}",
              f"  worker_timeout: {cfg.worker_timeout}"]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path
