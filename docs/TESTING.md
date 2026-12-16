# Testing: what the suite shares, and how it is kept apart

A test that passes only because of what an earlier test left behind is a
false green, and it fails later as a mystery red in a file that did nothing
wrong. This suite has one process, one filesystem and one clock, so four
kinds of state leak between tests. Each is closed by a fixture in
`backend/tests/conftest.py`, and each is guarded by a check that fails the
test which leaked rather than the file that trips over it.

## The four, and what closes each

| shared thing | what closes it | what happens without it |
|---|---|---|
| `os.environ` | `_env_is_restored` | a provider key set by one test made another test's provider exist; the hedge test passed in file order and failed alone |
| module-level registries (registered secrets, react decisions, live loops, egress stats, phone refs, rollup marks, command history) | `_registries_are_restored` | a registered secret is redacted from the next file's text |
| the filesystem under `/tmp` | tempfile's factories are wrapped per test | fourteen `mkdtemp` calls left a directory each, every run: one file left thirteen a run |
| the event loop policy | tests run their own coroutine with `asyncio.run`; sync helpers ask for `get_running_loop` | `get_event_loop()` raises "no current event loop" once anything earlier called `asyncio.run` |

The guard is `_no_state_leaks`, a pytest hook rather than a fixture: fixture
teardown order depends on declaration order, and the check has to run after
every teardown. It snapshots the environment, the ten registries and the top
level of `/tmp` before each test, compares after it, and fails with the keys,
containers or paths named.

`PYTEST_` and `COVERAGE_` variables are ignored: pytest sets them during a
test by design.

## The clock

Tests that sleep, compare against `time.time()` or ask what "today" is
depend on the machine's load and on when the run happens. Nothing here
freezes the clock yet; a test that needs a fixed instant should pass one in
rather than read the clock.

## Tests that need the internet

One test reaches the public internet: `test_skill_import.py::
test_live_raw_githubusercontent_import`, which fetches from
raw.githubusercontent.com. It carries `@pytest.mark.live`.

The gate (`scripts/regress_gate.py`) runs with `-m "not live"`, so a normal
run never depends on a CDN being up and a network failure there cannot read
as our bug. `GATE_LIVE=1` includes them, and so does a bare `pytest` run.

## How the network count was made

Counting hostnames in the tests is misleading: 183 tests name something that
looks like a real host, and almost all of them are citation strings in tests
whose transport is mocked. What answered the question was measuring at the
socket - wrap `socket.socket.connect` and record the destination per test:

```python
import socket
_orig = socket.socket.connect
HITS = {}
CUR = {"test": "?"}

def connect(self, address):
    HITS.setdefault(CUR["test"], set()).add(address)
    return _orig(self, address)

socket.socket.connect = connect

def pytest_runtest_setup(item):
    CUR["test"] = item.nodeid
```

Run pytest with that as a plugin (`PYTHONPATH=. pytest -p netprobe ...`) and
every test that opened a connection names its destination. That is how the
one live test above was found, and it is the method to use the next time
someone asks what the suite talks to.
