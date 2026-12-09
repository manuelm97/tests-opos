from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

from werkzeug.serving import make_server

from app import create_app

PROJECT_ROOT = Path(__file__).resolve().parent
APP_PROFILE_DIR = PROJECT_ROOT / "data" / "desktop_profile"
PORT = int(os.environ.get("PORT", "5050"))
LOCAL_URL = f"http://127.0.0.1:{PORT}"


def is_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.35)
        return s.connect_ex(("127.0.0.1", port)) == 0


def find_app_browser() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    for binary in ("msedge", "chrome", "brave"):
        found = shutil.which(binary)
        if found:
            return found
    return None


def launch_desktop_window(url: str) -> subprocess.Popen | None:
    browser = find_app_browser()
    if not browser:
        webbrowser.open(url)
        return None

    APP_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    args = [
        browser,
        f"--app={url}",
        f"--user-data-dir={APP_PROFILE_DIR}",
        "--window-size=1280,860",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    return subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main() -> None:
    if is_port_open(PORT):
        # App server already running: just open window
        launch_desktop_window(LOCAL_URL)
        return

    flask_app = create_app()
    server = make_server("0.0.0.0", PORT, flask_app, threaded=True)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    # Wait briefly until socket accepts connections
    for _ in range(30):
        if is_port_open(PORT):
            break
        time.sleep(0.1)

    proc = launch_desktop_window(LOCAL_URL)
    if proc is not None:
        try:
            proc.wait()
        finally:
            server.shutdown()
    else:
        # Fallback browser mode: keep running until interrupted
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            server.shutdown()


if __name__ == "__main__":
    main()
