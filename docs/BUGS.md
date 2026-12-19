# Solus on-device bug log (Galaxy A34 test phone)

Maintained by the phone test agent. Status: open / fixed in SHA / retested-pass SHA. No secrets in this file.
Builds: f82df30, 20ceb01 (CI 47681770544), f702b28 (47683645493), 14bd31d (47687251513), 93317c7 (47689230554), 8d2a182 (47690505814).

| id | found in | status |
|----|----------|--------|
| B01 click by label text on radio/checkbox fails | 20ceb01, 14bd31d | fixed 93317c7, retested-pass 93317c7 and 8d2a182 |
| B02 stale id click gives no hint | 20ceb01, 14bd31d | fixed 93317c7, retested-pass |
| B03 fill with a missing label returns ok:true | 20ceb01 | fixed 14bd31d (ok:false), retested-pass |
| B04 submit click returns "redirected to a blocked address" | 20ceb01 (chat path) | not reproduced on 14bd31d and later (submit lands on httpbin.org/post) |
| B05 browser_tabs unsupported but the front turn calls it | all builds to 8d2a182 | fixed on main: the phone host is never offered browser_tabs, uploads or downloads; pinned by tests/test_the_phone_browser_offers_what_it_can_do.py (PR #36) |
| B06 background worker and front turn share one browser, no lock; replies mix between prompts | 20ceb01 | fixed: every browser door takes the lease (PR #35, tests/test_browser_lease_every_door.py). Design note: the lease is per call, not per worker flow |
| B07 chat form-submit, multistep and research replies were empty or "researching/done" | 20ceb01 | form-submit and multistep fixed on 8d2a182, research3 open (inconclusive, see B09) |
| B08 Telegram replies leak to the owner's chat, config edit does not stick, token env re-added | f702b28 and earlier | fixed 8d2a182 (no telegram block after boot). Needs a behavioural no-answer check |
| B09 app stops answering HTTP 8787 when the screen is off or locked (Samsung freeze) even with stay_on=7 | f702b28 to 8d2a182 | fixed only with deviceidle whitelist on 02924dc (6 of 6 polls). Without it see B18 |
| B10 POST /v1/pause ignores {"paused":false}, only /v1/resume unpauses | f702b28 | fixed on main, pinned by tests/test_appapi.py::test_pause_with_paused_false_resumes |
| B11 front_repeat_break and auto_remember_error ("all providers unavailable, retry in 5s") events | 20ceb01 | auto_remember_error fixed (PR #32, tests/test_auto_remember_cooling_is_quiet.py); front_repeat_break: no defect found |
| B12 duplicate boot on relaunch (two boot events 22s apart) | 8d2a182 | backend refuses a second agent per data dir; embed stop now releases the claim and the boot line carries the pid (PR #28, tests/test_embed_releases_the_claim.py). Needs a phone retest |
| B13 multistep "go back to page 1" step not shown in tool calls | 8d2a182 | the "go back" miss is model behaviour. The real bug (a prefetched page not counted, the answer replaced by "page would not load") fixed in PR #51 (tests/test_a_page_read_before_the_loop_is_a_load.py). browser_back added 12-19, with the same address checks as open (tests/test_browser_back.py) |
| B14 worker final report lost: user gets "<title>, done." with no content (file name, headlines, population numbers). task 9 (research) never emits task_finish | 20ceb01 to 3617378 | fixed on main, pinned by tests/test_lost_report.py |
| B15 file_done fails with a bare name; pdf tool says "built NAME.pdf" but the file lives under out/ | 02924dc | fixed on main, pinned by tests/test_phone_regress.py::test_file_done_accepts_bare_name_of_file_in_out_dir |
| B16 false-positive secret guard: "Keep PINs and codes out of chat. I won't save that." on a harmless remember request, then "Got it" | 02924dc | fixed (PR #33, tests/test_a_harmless_remember_is_not_refused.py) |
| B17 same-prompt dedupe: repeating a prompt gets "Already did that one. Want a fresh one?" with no tools | 02924dc | dedupe is deliberate; fixed the case where the answer never reached him (PR #46, tests/test_a_repeat_is_deduped_only_when_he_saw_it.py) |
| B18 deep Doze or natural screen-off blocks 8787 without a device-idle exemption; foreground service and wake lock not enough | 02924dc | app now checks the Doze exemption honestly and asks on tap (PR #26, android/core DozeExemptionTest, backend tests/test_phone_doze_report.py). Needs the phone retest in docs/ANDROID-BUILD.md |
| B19 /v1/health battery_exempt:true while not in deviceidle whitelist (false positive); forced Doze still blocks | 3617378 | app now checks the Doze exemption honestly and asks on tap (PR #26, android/core DozeExemptionTest, backend tests/test_phone_doze_report.py). Needs the phone retest in docs/ANDROID-BUILD.md |

Statuses re-checked against main on 2026-12-19 (6adda57): every backend test named above passes there (50 passed; the Android DozeExemptionTest was not run in that check), and every PR named above reads merged on GitHub. B01-B04 and B07-B09 are unchanged.

## Details

### B01
Steps: POST /v1/tool browser_click {"text":"Medium"} on httpbin.org/forms/post.
Expected: radio checked. Actual on 20ceb01 and 14bd31d: "Browser error: app error: nothing clickable matched".
Cause: the device click path bypassed solus/browser.py. Retest 93317c7 and 8d2a182: click Medium and Onion pass, Next and Previous pass, login click lands on /secure.

### B04
Steps: chat prompt to fill and submit the httpbin form on 20ceb01. The click on id 13 returned "Browser error: redirected to a blocked address".
Later: tool and chat form-submit on 8d2a182 pass with the confirmation JSON.

### B06
Prompts sent back to back. A delegated worker kept running browser_open and pdf while the front turn filled the form. Fills returned "not found". Replies from one prompt were attributed to the next.

### B09
Steps: screen off for several minutes. Expected: /v1/health answers. Actual: connect timeout, pidof empty or frozen. Revived by unlock and foreground launch.
Seen 01:11 and 01:17 on 8d2a182 during the batch. research3 ran with no tool calls and no reply for 248s.

### B13
Prompt: "Open https://quotes.toscrape.com/js/ , tell me the first quote, then click Next and tell me the first quote on page 2, then go back to page 1."
Tools: browser_open, browser_state, browser_click, browser_wait. No second click.

### Passing on 02924dc/3617378 (not bugs)
form-submit, multistep (quotes), memory recall (teal, Meera), reminder fires, interrupt via /v1/stop then new question, chat-while-task (42 answered during the news task), /v1/tool click by text, login demo.

### Known limits
- Learned provider pace is in memory only. After a restart it starts again at limits.pace_start_rpm, so a crash loop could hit a provider hard before it relearns the safe rate. Set an explicit rpm on providers you know are strict.
