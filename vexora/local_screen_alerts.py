"""Opt-in, local Windows tray notifications for the passive screen monitor.

There is no game input, foreground activation, overlay hook or external delivery.
A separate tray icon exists only during an explicitly enabled monitor session.
"""
from __future__ import annotations

from pathlib import Path
import sys
import threading
import time


def supported() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import pystray
        return bool(pystray.Icon.HAS_NOTIFICATION)
    except (ImportError, OSError, RuntimeError):
        return False


class LocalScreenAlerts:
    def __init__(self):
        if not supported():
            raise RuntimeError("unavailable")
        import pystray
        from PIL import Image
        icon_path = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])) / "desktop" / "assets" / "vexora.ico"
        with Image.open(icon_path) as image:
            image = image.convert("RGBA")
        self.tray = pystray.Icon("VEXORA-screen", image, "VEXORA: уведомления мониторинга")
        self.closed = threading.Event()
        ready = threading.Event()
        def setup(icon):
            if not self.closed.is_set():
                icon.visible = True
                ready.set()
        self.thread = threading.Thread(target=self.tray.run, kwargs={"setup":setup}, daemon=True, name="vexora-screen-notify")
        self.thread.start()
        if not ready.wait(3):
            self.close()
            raise RuntimeError("unavailable")
        self.last = None
        self.cursor = 0

    def notify(self, rows):
        # No notification storm. Keep the full signal history in VEXORA;
        # system popups are a short reminder, never presumed live availability.
        fresh = [row for row in rows if row["id"] > self.cursor]
        if fresh:
            self.cursor = max(row["id"] for row in fresh)
        now = time.monotonic()
        if not fresh or (self.last is not None and now-self.last < 15) or self.closed.is_set():
            return
        self.last = now
        message = str(fresh[0]["message"]).split(" · ", 2)[-1][:210]
        if len(fresh)>1:
            message += f" · ещё {len(fresh)-1} (в VEXORA)"
        self.tray.notify(message, "VEXORA · Проверьте цену")

    def close(self):
        self.closed.set()
        try:self.tray.stop()
        except (OSError, RuntimeError):pass
        if self.thread.is_alive() and threading.current_thread() is not self.thread:self.thread.join(2)
