"""A free local port for a test's own Chromium.

The browser tests used fixed ports (9455 for every test in test_browser_ax,
9457 for both the vault and the credential-origin tests). CI runs four
workers and hands out tests one at a time, so two tests could run at once on
the same port: the second Chromium cannot bind it, or the second test talks
to the first test's browser while that one shuts down, and the step failed
with "Chromium did not start" (main CI, 2 of 3 runs on 12-23). Each Browser
now asks the system for a port of its own."""
import socket


def free_cdp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def endpoint() -> str:
    return f"http://127.0.0.1:{free_cdp_port()}"
