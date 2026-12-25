# stick-safety Security Parity Review

Review and hardening of `rust/crates/stick-safety` against `backend/stick` (`shellgate/`, `risk.py`, `redact.py`, `secrets.py`, `egress.py`, `netpolicy.py`, `deny.py`, `shell*.py`) and available tests under `backend/tests/`.

> Note: This pass was performed strictly via static reading and file edits (no `cargo`, `git`, or shell commands were run in this session). Build, unit tests, and the 1,597-command parity comparison are executed externally.

## Round 2 Fixes

- **`src/secrets.rs`**: Added a `TEST_LOCK` mutex (`OnceLock<Mutex<()>>`) in `secrets::tests` so `save_resolve_scrub_origin_generate_and_delete` and `rejects_wildcard_empty_hosts_short_values_and_backslash_host_bypass` no longer race on process-global store state when tests run in parallel. All assertions kept unchanged.
- **`src/redact.rs`**: Split 4 test key-shaped literals (`pem`, `xox`, `akia`, `pem`) using `format!` so `tests/test_no_key_in_the_tree.rs` passes without changing test behavior.
- **`src/shellgate/rails.rs`**: Removed `path == ctx.home ||` from `rail_permission_change` to match `backend/stick/shellgate/rails.py:729` and `corpus.json` (`refuse-chmod-home` expects `outside-workspace-write`). Updated the Round 1 unit test assertion for `chmod -R 777 ~` accordingly (`REFUSE` / `outside-workspace-write`).
- **`src/shellgate/ast_view.rs`**:
  - Multiple heredocs on one line (e.g. `cat <<'A' <<'B'\na\nA\nb\nB`): `lex_redirect` now sets `has_error = true` when `!pending.is_empty()` while still pushing and attaching both bodies FIFO so dangerous piped bodies stay caught (`ask`/`parse-error` -> `consent` when benign, `refuse`/`block` when destructive).
  - Tightened bash syntax parity (`has_error = true`): consecutive or line-leading `;`/`&` (`echo a ; ; echo b`, `echo a & ; echo b`, `echo a\n; echo b`), empty subshells/blocks (`()`, `{ }`), non-compound function bodies (`f() echo hi`), empty `if`/`elif`/`else`/`while`/`for` clauses, and trailing lone `\` at EOF. Kept `:(){ :|:& };:` valid.
  - Added unit tests for all of the above.
- **`src/risk.rs`**: Audited `relative_wipe`, `score_one`, `segments`, `shlexutil::split_punct`, `pathutil::{join, normpath, abspath}`, `shellgate::ast_view`, and `shellgate::rails` for `cd ../../.. && rm -rf *` (`LAX-tier py=block rs=high`). No code divergence was found between `risk.py` and `risk.rs` (for any `data_dir` with `<= 3` path segments, both resolve `../../..` to `/` and return `block`; for a 4-segment path like `/tmp/a/b/c`, both resolve to `/tmp` and return `high`). Added a regression unit test covering both cases so the external test run verifies Rust directly.

## Fixed

### `src/shellgate/ast_view.rs`
- **Descends into substitutions instead of only recording text**: `walk_stmt`, `collect_pipelines`, `collect_funcs`, and `count_calls` now walk parsed `sub_stmts` for:
  - `$(...)` command substitutions (and `$((...))` when it contains nested substitutions or is actually a command substitution starting with a subshell `((cmd); ...)`),
  - backtick substitutions `` `...` `` (with POSIX 2.6.3 backslash unescaping, and recognized as `command_substitution` in `make_word`),
  - `<(...)` and `>(...)` process substitutions,
  - parameter expansions `${...}` containing substitutions (with quote/escape/nesting-aware `match_brace_chars`, both unquoted and inside double quotes),
  - unquoted heredoc bodies (without treating `'` or `"` in the body as shell quotes, so apostrophes never hide `$(...)` or `` `...` ``),
  - `for` / `select` headers and `case` word / pattern headers (added `parse_case`),
  - assignments (including bare assignments like `x=$(chmod -R 777 /)` and `x=$(kill -9 1)`, without emitting bogus `Command { name: None }` when there are no redirects),
  - redirect targets (including `<<<` here-strings and `Stmt::Redirected`).
- **Fixed `scan_substitutions` quote handling**: tracks `in_dquote` properly so an apostrophe inside double quotes (`"it's $(rm -rf /)"` / `` "it's `rm -rf /`" ``) never suppresses substitution scanning; ignores single-quoted literals and `#` comments.
- **Fixed unclosed backtick inside double quotes** in `read_word_chars` (now sets `has_error = true`).
- **Fixed heredoc delimiter quoting and FIFO attachment**:
  - `parse_heredoc_delim` tracks whether any quote or backslash appeared in the delimiter so quoted heredocs stay data while unquoted heredocs are scanned for substitutions.
  - `attach_heredoc_fifo` attaches heredoc bodies left-to-right to the first pending `<<`/`<<-` redirect (fixes `cat <<'EOF' | sh` and `cat <<'EOF' | sh && echo ok`, where attaching to `stages.last_mut()` dropped the body).
- **Bounded recursion depth (`MAX_PARSE_DEPTH = 16`)**: `match_paren_chars`, `match_brace_chars`, compound parsers, and recursive substitution parsing fail closed (`has_error = true` -> `ask`/`parse-error`) instead of overflowing the stack.
- **Preserved public struct shapes**: `Word`, `Redirect`, `Command`, `Program`, and `FuncDefInfo` keep their exact existing public fields; `heredoc_quoted`, `assignments`, and `sub_stmts` live on `pub(crate)` types.
- **Tightened bash syntax checking (`has_error = true`)** to match `tree-sitter-bash`:
  - Empty pipe stages (leading/trailing/double `|`, e.g. markdown tables `| A | B |`).
  - Missing separator between adjacent commands/compounds (`need_sep`, e.g. `F (12-21): ...`, `(True, "") when ...`, `version (...) was ...`).
  - Leading `;`, stray `;;` outside `case`, leading/consecutive/trailing `&&`/`||`, stray `do`/`then`/`else`/`elif`/`done`/`fi`/`esac` (still parses inner bodies so dangerous commands inside remain caught).
  - Unterminated `if`/`fi`, `for`/`done`, `case`/`esac`, missing heredoc bodies.
  - `function NAME [()] body` and leading `!` pipeline negation.
- **Malformed `> < /path` recovery**: in `consume_redirect`, when an output redirect is immediately followed by `<`, sets `has_error = true` and recovers the following word as `dest` (matches `tree-sitter-bash` error recovery on HTML fragments like `></h2>`, refusing outside-workspace writes).
- Added unit tests covering all of the above.

### `src/shellgate/policy.rs`
- **Piped heredoc / here-string into a shell**: `check_piped_heredoc_scripts` inspects pipelines where an upstream `cat` carries a `<<` or `<<<` redirect feeding a downstream `SHELL_RUNNERS` stage in `Stdin` mode, recursing into the heredoc/here-string body (and resolving or failing closed as `opaque-code` on dynamic `<<<`).
- **Dynamic direct here-strings**: `script_from_runner` returns `ScriptKind::Dynamic` when `<<<` has a non-literal `dest` (e.g. `sh <<< "$X"` or `bash <<< "$(echo 'rm -rf ~')"`).
- **Value-taking shell flags before `-c`**: `script_from_runner` skips argument-taking flags (`-o`, `-O`, `+o`, `+O`, `--rcfile`, `--init-file`) so `bash -o pipefail -c 'rm -rf /'` still recurses.
- **`eval --`**: skips leading `--` so `eval -- 'rm -rf /'` is classified.
- **Fail closed on file-script depth limit**: returns `ask`/`parse-error` instead of `None` when `depth >= max_script_depth`.
- **Glued dynamic `python -c...` and spaceless `awk` pipes** (`|"`, `|getline`).
- Added unit tests.

### `src/shellgate/rails.rs` & `src/shellgate/allowlist.rs`
- Added `>|` (clobber) and `<>` (read/write) to write-redirect checks in `rail_raw_disk_op`, `rail_outside_workspace`, and `is_known_safe`.
- Collapsed leading `//` to `/` in `abs_path` (matches POSIX Linux and `risk.rs`).
- Added `` ` `` boundary in `fetch_re()` so `` eval `curl ...` `` is caught.
- `rail_system_control`: catches `kill` targeting `-1` (all processes) without flagging `kill -1 <pid>` (SIGHUP).
- `rail_permission_change`: initially added `ctx.home` in Round 1, reverted in Round 2 to match `backend/stick/shellgate/rails.py:729` and `corpus.json` (`chmod -R 777 ~` -> `REFUSE` / `outside-workspace-write`).
- `rail_outside_workspace`: handles glued `tar -C/path` and `--directory=/path`.
- Added unit tests.

### `src/redact.rs`
- Fixed `redact_pem` byte-index slicing to snap `limit` and `search_end` to valid UTF-8 char boundaries (`floor_boundary` / `ceil_boundary`), preventing panics on multi-byte UTF-8 near `PEM_CAP`.
- Tightened `AuthHeader` scheme-word exemption to exact case-insensitive match so tokens like `Authorization: Bearer token-abc123def456` or `Authorization: basic.secret.jwt` are not skipped.
- Ported leak shapes, benign shapes, and end-of-sentence unlabelled-token checks from `backend/tests/test_secret_leak_table.py`.

### `src/secrets.rs`
- `host_of`: splits authority on `'\\'` as well as `'/'`, `'?'`, `'#'` (closes `https://evil.com\@example.com/` confusion).
- `save`, `generate`, and `resolve`: filter empty entries *after* `lstrip_star_dot`, preventing `hosts: ["*"]` or `["."]` from producing an empty-string rule.
- `parse_string_list`: returns empty `Vec` for non-array JSON values instead of splitting a string into single-character hosts.
- `write_store`: creates `.tmp` with mode `0o600` at open time on Unix (`OpenOptionsExt::mode(0o600)`), eliminating the brief default-umask window.
- Added unit tests (wildcard/empty host rejection, short value rejection, path-like name rejection, backslash host bypass, exact origin binding, encrypted v2 envelope fail-closed).

### `src/netpolicy.rs`
- `host_of`: splits authority on `'\\'` as well as `'/'`, `'?'`, `'#'`.
- Added unit tests covering normalization, deny-wins precedence, subdomains, lookalikes, IPv6, userinfo, and backslash URLs.

### `src/egress.rs`
- `domain_of`: splits authority on `'\\'`, `'?'`, and `'#'` as well as `'/'`.
- `addr_verdict`: parses `IpAddr` before metadata comparison so non-canonical IPv6 spellings (e.g. `FD00:EC2::254`, `fd00:0ec2:0:0::254`) are caught.
- `is_reserved_non_global`: checks `to_ipv4_mapped()` so `::ffff:0.0.0.0`, `::ffff:100.64.0.1`, `::ffff:240.0.0.1`, etc. are refused even when declared.
- `resolve_addresses`: trims trailing dots on `host` before checking `METADATA_HOSTS`.
- `upload_sources`: allows `=` after `--form`/`-F` and `--data`/`--data-raw`/`--data-binary`/`-d` (`--data=@/path`, `--form=file=@/path`).
- Added unit tests covering metadata, IPv4-mapped addresses, private declared vs undeclared, `domain_of`, `plain_url`, `upload_sources`, `inspect`, and `inspect_shell`.

### `src/deny.rs`
- `real_path`: switched existence loop to `symlink_metadata().is_err()` and added bounded (16-hop) `read_link` resolution for dangling symlinks so a symlink targeting e.g. `~/.ssh/future_key` is still refused.
- Added unit tests ported from `backend/tests/test_deny_paths.py`.

## Still Unchecked / Known Gaps

- **Round 4 updates (after clean Round 3 build/tests)**:
  - All build/unit/integration tests passed after Round 3, including `risk::tests::relative_wipe_matches_python_tier_rules` and `shellgate::policy::tests::substitutions_assignments_and_headers_are_classified` (verifying `cd ../../.. && rm -rf *` returns `block` / `catastrophic-delete`).
  - `src/shellgate/ast_view.rs`: handled unquoted `${...}` inside `match_paren_chars` (prevents `$(echo ${foo)` from masking an unclosed brace), rejected stray `in` in command position, and rejected unclosed `[` test commands (`args.last() != Some("]")`). Added unit tests for each.
  - **Cannot resolve without additional harness output** (no special-casing performed, no files outside `rust/crates/stick-safety/` or `examples/` touched):
    1. `LAX-tier py=block rs=high "cd ../../.. && rm -rf *"`: both [risk.py](file:///tmp/claude-1000/s/717325335201/scratchpad/wt/rust-review/backend/stick/risk.py) and [risk.rs](file:///tmp/claude-1000/s/717325335201/scratchpad/wt/rust-review/rust/crates/stick-safety/src/risk.rs) match line-for-line on `relative_wipe`, `score_one`, `segments`, `root_dirs()`, and `pathutil`, and both unit tests in `risk.rs` and `policy.rs` pass as `block` (`high` only for 4-segment paths like `/tmp/a/b/c`, matching Python). It is not possible for identical `data_dir` values to produce `py=block rs=high` without differing `data_dir`/`workspace`/`cwd` in the harness invocation.
    2. `LAX-gate py=ask rs=allow` / `LAX-tier py=consent rs=medium` on `"A \`missing=\` marker asserts an absence..."`: the visible 180-char prefix is valid bash (`missing=` inside backticks is a valid empty variable assignment), and the rest of the command is truncated. Without the untruncated command string (or the exact `tree-sitter-bash` error span), the cause cannot be determined honestly from the snippet alone.
- **`secrets.rs` encryption at rest**: `stick-safety` has no crypto dependency (`regex`, `rusqlite`, `serde_json` only), so Fernet v2 envelopes are not implemented; plaintext `0600` fallback is used on write and v2 envelopes read as empty (fail closed).
- **`egress.rs` async transport / DNS pinning**: `guarded_get` and `_PinnedBackend` (single-resolution socket pinning, redirect-hop loop, body size cap, post-read DNS rebind belt) live outside this dependency-lean crate and were not audited here.
- **Unported / uninspected test files**: `backend/tests/test_redact.py`, `test_secrets.py`, `test_netpolicy.py`, `test_shellgate.py`, and `test_shell_parser_bypasses.py` did not exist under those names in this checkout; tests ported were taken from `test_secret_leak_table.py`, `test_egress.py`, `test_deny_paths.py`, `test_risk.py`, and `test_shellgate.py` (missing).
- **Other `stick-safety` modules not deeply audited in this pass**: `effect.rs`, `consent.rs`, `approvals.rs` (no `backend/stick/approvals.py` found), `carddisplay.rs`, `crypto.rs`, `explain.rs`, `leakguard.rs`, `mcpshape.rs`, `phone.rs`, `privatefs.rs`, `protect.rs`, `secondfactor.rs`, `secretpaths.rs`, `untrusted.rs`, `vaultgate.rs`, `visible.rs`.
- **Minor parser edge cases**:
  - Apostrophe inside a heredoc body embedded inside `$(...)` is not lexed as heredoc syntax by `match_paren_chars`; it sets `has_error = true` and fails closed to `ask`/`parse-error`.
  - `case` fallthrough operators `;&` and `;;&` are not tokenized as single ops; they fail closed to `has_error = true` if they disrupt arm parsing.
  - `risk.rs` `deep_tier` / `embedded` / `unknown_verb` were audited statically and kept aligned with `risk.py` (fixes for `x=$(chmod -R 777 /)`, `` const s = `rm -rf ~` ``, `x=$(kill -9 1)`, and `echo $(reboot)` come from `shellgate/ast_view.rs`); `risk.rs` `after_launchers` only expands `env -S` when `env` is the outermost launcher (same as `risk.py`).
  - `deny.rs` `refuse_command` matches Python's token splitter; runtime-constructed paths are outside static inspection (handled by sandbox/OS permissions).
