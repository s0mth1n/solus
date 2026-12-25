# stick-web: port notes

Rust port of Stick's web features, from `backend/stick/`:

| Rust module | Python source | State |
|---|---|---|
| `netpolicy.rs` | `netpolicy.py` | ported |
| `egress.rs` | `egress.py` (the fetch guard half) | ported |
| `webread.rs` | `webread.py`, `pageparse.page_text`, `browser.blocked_reason` | ported |
| `search.rs` | `search.py`, plus the keyless HTML engines and ranking/rescue rules from `tools.py` | ported |
| `world.rs` | `world.py` | ported |
| `dates.rs` | `dates.py` (relative dates, Hinglish clock, hint, annotate, dur) | ported, with gaps below |
| `pagewatch.rs` | `pagewatch.py` | ported |

No API key is needed for search. No user command (chat command) was added.

## What is ported

### URL policy and the fetch guard (`netpolicy`, `egress`)

- Allow/deny rules: deny wins; an allow list limits hosts; a rule covers its
  subdomains; rules are normalised (`*.Example.COM.` -> `example.com`).
- `host_of` follows `urllib.parse.urlsplit(...).hostname`, including a
  scheme-relative URL (`//example.com/x` has a host).
- Address rules: metadata addresses and names, link-local, unspecified,
  multicast, reserved, private and loopback ranges. Loopback and private pass
  only when the caller declared that host. Cloud metadata addresses and names
  are refused whatever was declared, and a metadata name is refused before the
  resolver is asked for it.
- One DNS resolution per hop: the answers the verdict was made on are pinned
  into the connection (`reqwest::ClientBuilder::resolve_to_addrs`), all of them
  tried in turn (IPv4 first).
- Every redirect hop is checked before it is fetched. Undeclared hosts,
  private and metadata addresses, loops and too many hops are refused. The
  target of a refused redirect is never connected to.
- The belt: the name is resolved once more after the body is read and a
  different answer is a refusal.
- A body cap that refuses while reading instead of truncating.
- The record (method, URL without query/fragment/credentials, host, verdict,
  why, hop), the counters, and an optional durable JSONL log (`egress.jsonl`,
  mode 0600, rotated at 1 MiB keeping three files).
- `guarded_get` and `guarded_post_json` share the same guard, and a refusal
  records the method that was actually tried.

### Page reading (`webread`)

- `read_page`: policy check, GET with retries on transient failures only, the
  25 s deadline, HTTP status reasons in plain words, content-type check, wall
  and consent page detection, min-text rules. A failed page carries no text.
- Extraction order: readability port (block scoring, parent/grandparent
  scores, sibling merge, chrome pruning by tag and by class/id words), then
  JSON-LD `articleBody` (including `@graph`), then whole-page text. The
  meta-description fallback is present in `structured_text` and named as a
  summary; it is not promoted to the page text, same as Python.
- Character references are decoded in the extracted article text, not only in
  page text: the reader gets `café`, not `caf&eacute;`.
- `page_text`: one line per block, scripts/styles/head dropped, entities
  decoded, inner whitespace collapsed.
- `passages`, `terms`, `blocks`: verbatim excerpts ranked by term overlap
  weighted by rarity, opening block kept when nothing matches.
- `blocked_reason` ported from `browser.py`, with the same title, text and URL
  patterns.

### Search (`search`)

- `SearchConfig` with the defaults from `config.py`.
- Provider chain: `ddgs`, `keenable`, `searxng`, in config order (unknown
  names ignored). An empty `chain` falls back to the keyless pair, as an empty
  config list does. Failover, per-provider cooldown on failures, and an empty
  answer never cools a provider. `SearchError::Empty` vs `SearchError::Down`.
- DDG provider: keyless DuckDuckGo HTML endpoint with query rephrasings
  (`ddgs_variants`), per-query exponential backoff, one-second spacing, and
  title/snippet parsing.
- Keenable provider: `X-Keenable-Title: Stick`, JSON body, 400/402/403 are
  deterministic hops, 429/5xx are down errors. JSON that is not an object, or
  whose `results` is not a list, is a down error (a cooldown), as Python's
  `.get` raising is.
- SearXNG provider: `format=json`, `content` as the snippet, and the same
  shape rule as Keenable.
- Keyless HTML engine layer: bing, five public SearXNG instances, wikipedia,
  ddg, ddg-lite; their parsers; per-engine holds (60 s on 403/429/5xx, 300 s on
  a refusal, 3600 s when a JSON engine answers something that is not its
  shape). A Wikipedia answer that is not its JSON is an empty answer, not a
  dead engine, because Python's parser catches its own errors.
- Ranking (`ask_weights`, `ask_cover`, `rank_results`: OFF-TOPIC and WEAK
  MATCH notes, generic-title drop), `rescue_query`, `top_result_url`.
- `SearchCache`: in-memory TTL cache with per-query single-flight gates.

### World facts (`world`)

- Weather wording from an Open-Meteo payload (`weather_line`, `weather_words`),
  place labels, haversine distance, straight-line vs road distance wording.
- Unit conversion table, temperature offsets, `convert_with_rate`,
  `known_units`, `is_currency`.
- `date_math`: weekday with relative wording, days between, add days. Error
  lines quote the bad value as Python's `%r` does.

### Dates (`dates`)

- `resolve` for English and Hinglish (Latin script) day words, weekdays with
  next/this/last/coming, "in N units", "N units ago/from now/later",
  next week/month, "in <month>", day-month-year and month-day-year phrases.
- `hint` prompt block, `annotate` stored facts, `dur`, `clock`, `when`.
- Example: "remind me next monday" with today 2026-12-09 gives
  `Monday 2026-12-14`; "kal shaam paanch baje" gives 17:00.

### Page watches (`pagewatch`)

- `mask` (clocks, "ago", viewers, view counters, copyright years),
  `lines`, `phrases`, `view` (focus keeps a line and the next, ignore drops
  lines), `fingerprint`, `diff` (skeleton match as one "is now" change,
  quotes the masked change and limits them), `rule`, `describe`, `judge`.
- All plain-word conditions from the Python tests are covered: numeric
  below/above/at most/at least with optional currency, `k`, and a named
  measure subject; text appearing/disappearing; "no longer says"; "page says".
- An operator word with no number after it does not end the search: "price
  under review, price below 100" reads the `below 100` that follows, as the
  Python pattern does in one pass.

## Review pass (this change)

`spawn_agents` is not available in this environment, so the parallel review
was done by the assistant itself, one module at a time, against the Python
source and its tests. To keep the comparison honest, a temporary differential
harness ran the Python functions and the Rust functions over 248 cases and
compared the answers: page-watch rules, masks, diffs and lines; date
resolution, hints and annotation; unit conversion and date arithmetic;
weather words; the search parsers, ranking, rescue query and coverage; page
text, readability extraction and structured data. The harness and its cases
were removed after the review; only the fixes and their regression tests stay.

Findings fixed:

- `pagewatch::rule` stopped at the first operator word it found. When that
  word had no number after it (`under review`) the rule came back `None`,
  while Python moved on to the next match (`below 100`). The operator search
  now tries every occurrence, earliest first and the longer phrase first at
  one position.
- `egress`: a refused POST was recorded as a GET. `refuse` now takes the
  method of the call.
- `egress`: a metadata host was resolved before it was judged. The host is
  now judged first, as in Python, so `resolve_addresses` refuses it without
  asking the resolver.
- `egress`: the private-address table now includes `0.0.0.0/8`, `100::/64`
  and `2001:db8::/32`, and `64:ff9b::/96` is refused as reserved, matching
  Python's `ipaddress` verdicts.
- `netpolicy::host_of`: a scheme-relative URL lost its host, so a deny rule
  could be bypassed by `//host/path`. It now reads the authority like
  `urlsplit`.
- `webread`: character references in extracted article text were left raw.
  The tokenizer now decodes them, and the named-entity table covers Latin-1
  letters, currency, punctuation and the common typographic names (not the
  whole HTML5 table; an unknown name is kept as written).
- `webread::readability_text` broke a score tie the other way from Python
  (`max_by` keeps the last key, Python's `max` the first). The first
  container now wins.
- `search`: a Keenable or SearXNG answer that was valid JSON but not an
  object with a list under `results` was read as an empty answer. Python
  raises there, so it is now a down error and the provider cools. The
  Wikipedia parser, which catches its own errors in Python, stays an empty
  answer.
- `search`: an empty provider chain tried nobody; it now falls back to
  `ddgs`, `keenable`.
- `search::ask_cover` returned `-0.0` when nothing matched (Rust's `sum()`
  of an empty `f64` iterator is negative zero). It returns `0.0`.
- `world::date_math` error lines now quote the bad date or operation the way
  Python's `%r` does (single quotes).

## What is not ported

- **`egress.inspect` / argument egress inspection and shell egress.** The
  task scope is the URL policy that applies to fetching. Shell destination
  extraction (`shell_destinations`, `detect_direction`, `upload_sources`,
  `inspect_shell`) and the credential-shape inspection of outbound tool
  arguments are not in this crate.
- **`trafilatura`.** There is no optional Python-quality extractor; the
  readability port, structured data and page text are the whole extractor.
  `byline` and `published` therefore stay empty.
- **The `ddgs` Python library.** The Rust `ddgs` provider reads the keyless
  DuckDuckGo HTML endpoint directly, so no Python package is needed.
- **The full HTML5 named-entity table.** The table here covers the common
  Latin-1, currency and typographic names; an entity it does not know is left
  as written rather than dropped. Numeric references are all decoded.
- **The tool layer around search:** the store-backed cache
  (`search_cache` table), the `<untrusted>` wrapper (`_search_block`),
  `search_is_weak`, `named_engine` and the "no results" / "search is
  unreachable" sentences stay in the agent/tools layer.
- **Fetch callers that live in `tools.py`:** `_web_fetch`, `_web_research`,
  page-text storage, extract budget and the `web_fetch` tool wording.
- **World fetchers:** geocoding, forecast, exchange rate and route HTTP calls
  stay in the caller; this crate has the parsing and wording only.
- **Watch loop:** fetching, retry-after, failure counters, quiet hours and
  alert text stay in `stick-agent`. This crate decides (view, fingerprint,
  diff, rule, judge).
- **Dates timezone helpers:** `set_zone`, `day_in`, `date_in`, `owner_str`,
  `hour_in` need a timezone database (`chrono-tz`); relative-date arithmetic
  here is timezone-free on `NaiveDate`.
- **Devanagari transliteration** in `dates.in_latin`: the Python module uses
  `translit.to_latin`; this crate reads Latin-script Hinglish only.
- **Global mutable policy:** Python's `netpolicy.configure` is process-global.
  Rust `Policy` is a value; `with_env()` / `from_env()` add
  `STICK_NET_ALLOW` / `STICK_NET_DENY` explicitly.

## Where the Rust port does better

- **No blocking resolver on the event loop.** DNS runs in `spawn_blocking`.
- **No DNS rebinding window.** The judged addresses are passed straight to
  the HTTP client (`resolve_to_addrs`), instead of patching an httpx pool, so
  the pinned answer works for HTTPS names and multi-answer hosts the same way.
- **SearXNG and Keenable fetches go through the guard.** Python's `search.py`
  used a bare `httpx.AsyncClient` for those two providers; every engine fetch
  there now gets redirect and address checks.
- **Streaming body cap.** A response over `max_bytes` is refused while it is
  read, and the reason names the hop when it happened after a redirect.
- **No panic on a non-ASCII URL.** The scheme check uses
  `starts_with` on a lowercased copy, not byte slicing.
- **Documentation, benchmark and metadata ranges are refused**
  (192.0.2.0/24, 198.18.0.0/15, 198.51.100.0/24, 203.0.113.0/24, 0.0.0.0/8,
  2001:db8::/32, 64:ff9b::/96, the metadata addresses), matching or tightening
  Python's `ipaddress` verdicts.
- **Engine order holds across the whole search budget** and a JSON engine that
  answers HTML is held, not retried every query.
- **One small tokenizer instead of a DOM library.** `webread` has no HTML5
  parser dependency: a focused tokenizer builds only the tree the readability
  scoring needs, which keeps the crate lean for a 1 core / 2 GB box.
- **Errors say why.** Refused engine fetches carry the guard's sentence (with
  the judged address), not just the category.
- **Egress log file is kept at 0600 on every write**, not only at creation.

## Tests

`cargo test -p stick-web`: **120 tests, all pass.**

| Suite | Tests |
|---|---|
| `src/netpolicy.rs` unit tests | 5 |
| `src/search.rs` unit tests | 3 |
| `tests/dates_tests.rs` | 11 |
| `tests/egress_tests.rs` | 24 |
| `tests/pagewatch_tests.rs` | 14 |
| `tests/search_tests.rs` | 24 |
| `tests/webread_tests.rs` | 22 |
| `tests/world_tests.rs` | 17 |
| **Total** | **120** |

The tests added in this review are the regression tests for the findings
above: the operator scan, the POST record, the metadata name, the address
table, the scheme-relative host, entity decoding, the readability tie, the
parser shape rule, the empty chain and the negative zero.

Network in tests uses fake local HTTP servers on loopback only (`tests/common`).
No test opens a socket to the internet. Address policy tests use a static or
flipping resolver, so DNS is never asked.

## Dependencies added

`regex`, `url`, `chrono`, `serde_json` and the workspace's `reqwest`,
`tokio`, `async-trait`, `serde`, `thiserror`. No HTML parser, base64 crate,
search library or entity crate was added; base64url unwrapping for Bing is a
small function in `search.rs`, and the entity table is a match in
`webread.rs`.
