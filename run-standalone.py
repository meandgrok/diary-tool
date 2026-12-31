#!/usr/bin/env python3
"""roseDIARY standalone launcher: starts the server and opens it in the browser."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SERVER = ROOT / "prod" / "dry_sys" / "server.py"
PORT = os.environ.get("DRY_PORT", "43196")
URL = f"http://127.0.0.1:{PORT}/"
HEALTH = f"http://127.0.0.1:{PORT}/api/health"
STOP = threading.Event()


def healthy() -> bool:
    try:
        with urllib.request.urlopen(HEALTH, timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def main() -> int:
    open_browser = "--no-open" not in sys.argv[1:]
    if healthy():
        print(f"roseDIARY is already running at {URL}")
        if open_browser:
            webbrowser.open(URL)
        return 0
    proc = subprocess.Popen([sys.executable, str(SERVER)], cwd=str(SERVER.parent))
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    print(f"roseDIARY on {URL} (loopback only). Press Ctrl+C to stop.", flush=True)
    if open_browser:
        def opener() -> None:
            for _ in range(100):
                if healthy():
                    webbrowser.open(URL)
                    return
                if proc.poll() is not None or STOP.is_set():
                    return
                time.sleep(0.2)
        threading.Thread(target=opener, daemon=True).start()
    try:
        while proc.poll() is None and not STOP.is_set():
            time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
