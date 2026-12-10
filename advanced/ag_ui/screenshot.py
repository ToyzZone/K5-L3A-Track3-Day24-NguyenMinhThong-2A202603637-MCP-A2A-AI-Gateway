"""Screenshot the AG-UI page once its autorun is finished (headless Edge over CDP, stdlib only).

``--headless --screenshot --virtual-time-budget`` does not wait for a streaming response: a run
whose tool call is retried (0.5 s+ backoff) gets captured half-way. This script waits for
``window.autorunDone`` (set by index.html after the run and the ?ask= questions) instead.

    python advanced/ag_ui/screenshot.py "http://127.0.0.1:8020/?case=X&autorun=1&ask=..." out.png
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

EDGE = "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
WIDTH, HEIGHT = 1400, 1000


def screenshot(url: str, out: Path, timeout: float = 60.0) -> None:
    to_browser_r, to_browser_w = os.pipe()
    from_browser_r, from_browser_w = os.pipe()

    def child_fds() -> None:  # --remote-debugging-pipe reads fd 3, writes fd 4
        os.dup2(to_browser_r, 3)
        os.dup2(from_browser_w, 4)

    browser = subprocess.Popen(
        [
            EDGE,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--remote-debugging-pipe",
            f"--user-data-dir={tempfile.mkdtemp()}",
            f"--window-size={WIDTH},{HEIGHT}",
        ],
        preexec_fn=child_fds,
        pass_fds=(3, 4),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    os.close(to_browser_r)
    os.close(from_browser_w)
    ids, buffer = itertools.count(1), b""

    def send(method: str, session: str | None = None, **params: object) -> dict:
        nonlocal buffer
        msg_id = next(ids)
        message = {"id": msg_id, "method": method, "params": params}
        if session:
            message["sessionId"] = session
        os.write(to_browser_w, json.dumps(message).encode() + b"\0")
        while True:  # skip CDP events until our reply arrives
            while b"\0" not in buffer:
                chunk = os.read(from_browser_r, 1 << 16)
                if not chunk:
                    raise RuntimeError("browser closed the pipe")
                buffer += chunk
            raw, _, buffer = buffer.partition(b"\0")
            reply = json.loads(raw)
            if reply.get("id") == msg_id:
                if "error" in reply:
                    raise RuntimeError(f"{method}: {reply['error']}")
                return reply["result"]

    try:
        target = send("Target.createTarget", url="about:blank")["targetId"]
        session = send("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        send(
            "Emulation.setDeviceMetricsOverride",
            session,
            width=WIDTH,
            height=HEIGHT,
            deviceScaleFactor=1,
            mobile=False,
        )
        send("Page.navigate", session, url=url)
        deadline = time.monotonic() + timeout
        while not send("Runtime.evaluate", session, expression="window.autorunDone === true")[
            "result"
        ].get("value"):
            if time.monotonic() > deadline:
                raise TimeoutError(f"page not done after {timeout}s")
            time.sleep(0.3)
        png = send("Page.captureScreenshot", session, format="png")["data"]
        out.write_bytes(base64.b64decode(png))
    finally:
        browser.kill()
        browser.wait()


if __name__ == "__main__":
    screenshot(sys.argv[1], Path(sys.argv[2]))
    print(f"saved {sys.argv[2]}")
