"""Local VEXORA desktop shell. No changes to Windows startup until toggled by the user."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

if __package__ in (None, "") and not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _dispatch_ocr_worker(argv: list[str]) -> int:
    """Internal worker has no desktop imports, app config, DB or profile."""
    class WorkerParser(argparse.ArgumentParser):
        def error(self, _message):
            raise ValueError("Invalid OCR worker arguments")

    parser=WorkerParser(add_help=False,allow_abbrev=False)
    parser.add_argument("--ocr-worker",choices=("probe","recognize"),required=True)
    parser.add_argument("--ocr-session",type=Path,required=True)
    try:
        args=parser.parse_args(argv)
    except (ValueError,argparse.ArgumentError):
        return 3
    from vexora.ocr_worker import run_worker
    return run_worker(args.ocr_worker,args.ocr_session)


# This must execute before importing vexora.app, whose module-level app
# resolves the user's data directory. The deliberately credential/profile-free
# OCR subprocess is not a desktop or server process, especially on Windows
# where Path.home() cannot resolve a profile without HOME variables.
if __name__ == "__main__" and "--screen-ocr-worker" in sys.argv[1:]:
    if sys.argv[1:] != ["--screen-ocr-worker"]:
        sys.exit(3)
    from vexora.screen_ocr_worker import run_pipe_worker
    sys.exit(run_pipe_worker())

if __name__ == "__main__" and any(
        arg.split("=",1)[0] in {"--ocr-worker","--ocr-session"} for arg in sys.argv[1:]):
    sys.exit(_dispatch_ocr_worker(sys.argv[1:]))


from dataclasses import replace
import json
import logging
import os
import socket
import subprocess
import tempfile
import threading
import time
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener, urlopen
import webbrowser

import uvicorn

from vexora.app import create_app
from vexora.config import Config, EMBED_PARENT_ORIGINS, valid_embed_token

LOG = logging.getLogger("vexora.desktop")
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
ICON_PATH = ROOT / "desktop" / "assets" / "vexora.ico"
WINDOWS = sys.platform == "win32"
STARTUP_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_NAME = "VEXORA"
PREFS_DEFAULT = {"minimize_to_tray": True, "windows_notifications": False}


def _request(url: str, path: str, token: str = "") -> bytes:
    headers = {"Authorization": "Bearer " + token} if token else {}
    with urlopen(Request(url + path, headers=headers), timeout=3) as response:
        return response.read()


def _json_request(url: str, path: str, token: str = ""):
    return json.loads(_request(url, path, token))


class Core:
    """Own one bounded-loopback uvicorn instance, with an already reserved socket."""

    def __init__(self, config: Config, preferred_port: int = 8765):
        self.config = config
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.socket.bind(("127.0.0.1", preferred_port))
        except OSError:
            if not preferred_port:
                self.socket.close()
                raise
            self.socket.bind(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.socket.getsockname()[1]}"
        self.server = uvicorn.Server(uvicorn.Config(
            create_app(config), host="127.0.0.1", access_log=False, log_config=None,
            proxy_headers=False, timeout_graceful_shutdown=4,
        ))
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [self.socket]},
            daemon=True, name="vexora-core",
        )

    def start(self):
        self.thread.start()
        for _ in range(80):
            if self.server.started:
                return
            if not self.thread.is_alive():
                break
            time.sleep(0.1)
        self.stop()
        raise RuntimeError("Не удалось запустить локальное ядро VEXORA.")

    def stop(self):
        self.server.should_exit = True
        if self.thread.ident is not None:
            self.thread.join(5)
        self.socket.close()


def _startup_command() -> str:
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command += [str(Path(__file__).resolve())]
    return subprocess.list2cmdline([*command, "--hidden"])


def _autostart() -> bool:
    if not WINDOWS:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_KEY) as key:
            command, _ = winreg.QueryValueEx(key, STARTUP_NAME)
        return command == _startup_command()
    except FileNotFoundError:
        return False


def _set_autostart(enabled: bool):
    if not WINDOWS:
        raise OSError("Автозапуск доступен только в Windows.")
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, STARTUP_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, STARTUP_NAME, 0, winreg.REG_SZ, _startup_command())
        else:
            try:
                winreg.DeleteValue(key, STARTUP_NAME)
            except FileNotFoundError:
                pass


class SingleInstance:
    """One GUI owner per application database on Windows."""
    def __init__(self, path: Path):
        self.path = path
        self.opened = None

    def claim(self) -> bool:
        if not WINDOWS:
            return True
        import msvcrt
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.opened = self.path.open("a+b")
        try:
            self.opened.seek(0)
            msvcrt.locking(self.opened.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            self.opened.close()
            self.opened = None
            return False

    def release(self):
        if self.opened is not None:
            import msvcrt
            self.opened.seek(0)
            try:
                msvcrt.locking(self.opened.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                self.opened.close()
                self.opened = None


class DesktopApi:
    """The webview may change these three documented booleans, never execute commands."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()
        self._prefs = dict(PREFS_DEFAULT)
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(old, dict):
                self._prefs.update({k: old[k] for k in PREFS_DEFAULT if isinstance(old.get(k), bool)})
        except (OSError, ValueError):
            pass
        self._tray = False
        self._windows_notification_supported = False

    def desktop_status(self):
        with self._lock:
            return {
                "windows": WINDOWS, "tray": self._tray,
                "autostart": _autostart(), "notification_supported": self._windows_notification_supported,
                **self._prefs,
            }

    def desktop_preference(self, key: str, enabled: bool):
        if not WINDOWS or not isinstance(enabled, bool) or key not in {*PREFS_DEFAULT, "autostart"}:
            return {"error": "Эта настройка недоступна."}
        try:
            with self._lock:
                if key == "autostart":
                    _set_autostart(enabled)
                else:
                    prefs = {**self._prefs, key: enabled}
                    self._path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = self._path.with_suffix(".tmp")
                    tmp.write_text(json.dumps(prefs, ensure_ascii=False) + "\n", encoding="utf-8")
                    tmp.replace(self._path)
                    self._prefs = prefs
        except OSError:
            return {"error": "Windows не удалось сохранить локальную настройку."}
        return self.desktop_status()


class WindowsShell:
    def __init__(self, core: Core, hidden: bool):
        self.core = core
        self.api = DesktopApi(core.config.db_path.parent / "desktop.json")
        self.hidden = hidden
        self.stop_event = threading.Event()
        self.window = None
        self.tray = None

    def _show(self, *_):
        if self.window is not None:
            self.window.show()
            self.window.restore()
        else:
            webbrowser.open(self.core.url + "/")

    def _quit(self, *_):
        self.stop_event.set()
        if self.window is not None:
            self.window.destroy()
        if self.tray is not None:
            self.tray.stop()

    def _close_window(self):
        if not self.stop_event.is_set() and self.tray is not None and self.api.desktop_status()["minimize_to_tray"]:
            self.window.hide()
            return False
        self.stop_event.set()
        return True

    def _setup_tray(self):
        try:
            import pystray
            from PIL import Image
            with Image.open(ICON_PATH) as icon_file:
                icon = icon_file.convert("RGBA")
            tray = pystray.Icon("VEXORA", icon, "VEXORA", pystray.Menu(
                pystray.MenuItem("Открыть VEXORA", self._show, default=True),
                pystray.MenuItem("Выйти", self._quit),
            ))
            # Windows supports putting the notification icon on its own dedicated thread.
            ready = threading.Event()
            def setup(i):
                i.visible = True
                ready.set()
            threading.Thread(target=tray.run, kwargs={"setup":setup}, daemon=True, name="vexora-tray").start()
            if ready.wait(3):
                self.tray = tray
                self.api._tray = True
                self.api._windows_notification_supported = bool(tray.HAS_NOTIFICATION)
        except (ImportError, OSError, RuntimeError):
            LOG.warning("Системный трей Windows недоступен.")

    def _notify(self):
        cursor = None
        while not self.stop_event.wait(10):
            try:
                current = self.api.desktop_status()
                if not current["windows_notifications"]:
                    cursor = None
                    continue
                path = "/api/notifications?limit=1" if cursor is None else f"/api/notifications?after_id={cursor}&limit=100"
                rows = _json_request(self.core.url, path, self.core.config.api_token)
                if cursor is None:
                    cursor = max((int(row["id"]) for row in rows), default=0)
                    continue
                for row in rows:
                    cursor = max(cursor, int(row["id"]))
                    # Screen-monitor popups have their own session-level
                    # opt-in and rate limit; avoid duplicate tray notifications.
                    if row.get("read") or row.get("source")=="manual:screen-monitor":
                        continue
                    name = str(row.get("name") or row.get("item_id") or "Рыночный сигнал")[:70]
                    price = row.get("price")
                    message = name if price is None else f"{name} · ${int(price):,}".replace(",", " ")
                    self.tray.notify(message, "VEXORA · " + ("Демо-сигнал" if self.core.config.demo else "Рыночный сигнал"))
            except (ValueError, OSError, RuntimeError, TypeError):
                # No retry storm and no secrets/notification payloads in logs.
                continue

    def run(self):
        self._setup_tray()
        if self.tray is not None and self.tray.HAS_NOTIFICATION:
            threading.Thread(target=self._notify, daemon=True, name="vexora-windows-notify").start()
        try:
            import webview
            webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
            webview.settings["ALLOW_DOWNLOADS"] = True
            self.window = webview.create_window(
                "VEXORA", self.core.url + "/", js_api=self.api, width=1260, height=820,
                min_size=(430, 520), hidden=bool(self.hidden and self.tray), background_color="#090d14",
                text_select=True,
            )
            self.window.events.closing += self._close_window
            self.window.events.initialized += lambda renderer: False if renderer != "edgechromium" else None
            profile = self.core.config.db_path.parent / "webview"
            profile.mkdir(parents=True, exist_ok=True)
            webview.start(gui="edgechromium", private_mode=False, storage_path=str(profile),
                          icon=str(ICON_PATH))
            if not self.stop_event.is_set():
                self.window = None
                raise RuntimeError("WebView2 не запустился")
        except Exception:
            self.window = None
            LOG.warning("WebView2 недоступен. Открывается системный браузер.")
            webbrowser.open(self.core.url + "/")
            if self.tray:
                self.stop_event.wait()
            else:
                LOG.warning("Фоновый режим без трея. Для выхода используйте Ctrl+C.")
                while not self.stop_event.wait(1):
                    pass
        finally:
            self.stop_event.set()
            if self.tray is not None:
                self.tray.stop()


class EmbeddedParent:
    """Stop the child on parent loss, even without a stop marker.

    Windows holds a synchronization handle to the original NEXORA PID, rather
    than reopening a potentially reused numeric PID on every poll. This also
    handles the PyInstaller bootloader/inner process distinction.
    """

    def __init__(self, raw_pid: str | None):
        self.pid = None
        self.handle = None
        self.kernel = None
        if raw_pid is None:
            return
        if not raw_pid.isascii() or not raw_pid.isdigit() or len(raw_pid) > 10:
            raise ValueError("Некорректный идентификатор родительского процесса")
        self.pid = int(raw_pid)
        if not 1 < self.pid <= 0xFFFFFFFF or self.pid == os.getpid():
            raise ValueError("Некорректный идентификатор родительского процесса")
        if WINDOWS:
            import ctypes
            from ctypes import wintypes
            self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            self.kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            self.kernel.OpenProcess.restype = wintypes.HANDLE
            self.kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            self.kernel.WaitForSingleObject.restype = wintypes.DWORD
            self.kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            self.kernel.CloseHandle.restype = wintypes.BOOL
            self.handle = self.kernel.OpenProcess(0x00100000, False, self.pid)  # SYNCHRONIZE
            if not self.handle:
                raise RuntimeError("Родительский процесс недоступен")

    def alive(self) -> bool:
        if self.pid is None:
            return True
        if WINDOWS:
            return self.kernel.WaitForSingleObject(self.handle, 0) == 0x102  # WAIT_TIMEOUT = alive
        try:
            os.kill(self.pid, 0)
            return True
        except ProcessLookupError:
            return False
        except (PermissionError, OverflowError, OSError):
            return False

    def close(self) -> None:
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _embedded_paths(ready: Path, stop: Path) -> tuple[Path, Path]:
    # Require a fresh, existing session directory supplied by NEXORA. The
    # directory is private to the user, and only the readiness file is written.
    if not ready.is_absolute() or not stop.is_absolute() or not ready.name or not stop.name:
        raise ValueError("Требуются абсолютные пути файлов сеанса")
    parent = ready.parent.resolve(strict=True)
    if not parent.is_dir() or parent != stop.parent.resolve(strict=True):
        raise ValueError("Файлы сеанса должны находиться в одной существующей папке")
    ready, stop = parent / ready.name, parent / stop.name
    if ready == stop or os.path.normcase(str(ready)) == os.path.normcase(str(stop)):
        raise ValueError("Файлы готовности и остановки должны различаться")
    if os.path.lexists(ready):
        raise ValueError("Файл готовности должен быть новым")
    return ready, stop


def _write_embedded_ready(path: Path, url: str) -> None:
    fd, name = tempfile.mkstemp(prefix=".vexora-ready-", suffix=".tmp", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump({"protocol": 1, "url": url + "/", "pid": os.getpid()}, stream,
                      ensure_ascii=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if os.path.lexists(path):
            raise FileExistsError("Файл готовности уже существует")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _probe_embedded(core: Core, origin: str) -> None:
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *_args, **_kwargs):
            return None
    # No proxy or redirects for a local bearer credential, even if shell proxy
    # variables were inherited from the parent.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(Request(core.url + "/api/status", headers={
        "Authorization": "Bearer " + core.config.api_token,
    }), timeout=4) as response:
        status = json.load(response)
        if status.get("mode") != "production":
            raise RuntimeError("Неверный режим ядра")
    with opener.open(core.url + "/__vexora_embed", timeout=4) as response:
        if json.load(response) != {"protocol": 1, "parent_origin": origin}:
            raise RuntimeError("Протокол встроенного ядра не подтверждён")
    with opener.open(core.url + "/", timeout=4) as response:
        if response.headers.get_content_type() != "text/html":
            raise RuntimeError("Интерфейс VEXORA не собран")


def run_embedded(ready_file: Path, stop_file: Path) -> int:
    """NEXORA-owned local service; never open a window, tray icon or browser."""
    core = lock = parent = None
    published = False
    try:
        ready, stop = _embedded_paths(ready_file, stop_file)
        raw_token = os.environ.get("VEXORA_API_TOKEN", "")
        origin = os.environ.get("VEXORA_EMBED_PARENT_ORIGIN", "")
        if not valid_embed_token(raw_token) or origin not in EMBED_PARENT_ORIGINS:
            raise ValueError("Отсутствует действительный ключ или родительский источник")
        config = Config.from_env()
        if config.demo:
            raise ValueError("Встроенный режим не использует демонстрационную базу")
        config = replace(config, allowed_hosts=("127.0.0.1",), embedded_parent_origin=origin)
        parent = EmbeddedParent(os.environ.get("VEXORA_EMBED_PARENT_PID"))

        def stopping() -> bool:
            return os.path.lexists(stop) or not ready.parent.is_dir() or not parent.alive()

        if stopping():
            return 0
        # Reuse the existing VEXORA data and the same singleton lock as the
        # standalone Windows launcher. Do not spawn a second monitor on it.
        lock = SingleInstance(config.db_path.with_suffix(".desktop.lock"))
        if not lock.claim():
            LOG.error("VEXORA уже запущена в другом окне.")
            return 4
        if stopping():
            return 0
        core = Core(config, preferred_port=0)
        core.start()
        _probe_embedded(core, origin)
        if stopping():
            return 0
        _write_embedded_ready(ready, core.url)
        published = True
        while not stopping():
            if not core.thread.is_alive():
                LOG.error("Встроенное ядро завершилось до остановки сеанса.")
                return 5
            core.thread.join(0.2)
        return 0
    except KeyboardInterrupt:
        return 0
    except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as exc:
        # Do not emit arbitrary exception text, inherited environment, paths,
        # bearer token, or local data in embedded process output.
        LOG.error("Не удалось запустить встроенное ядро VEXORA (%s).", type(exc).__name__)
        return 3
    finally:
        if core is not None:
            core.stop()
        if lock is not None:
            lock.release()
        if parent is not None:
            parent.close()
        if published:
            try:
                ready.unlink(missing_ok=True)
            except OSError:
                pass


def test_bundled_core():
    with tempfile.TemporaryDirectory(prefix="vexora-smoke-") as tmp:
        cfg = replace(Config.from_env(), db_path=Path(tmp) / "smoke.sqlite3", demo=False,
                      api_token="", telegram_configured=False, start_monitor=False)
        core = Core(cfg, 0)
        core.start()
        try:
            status = _json_request(core.url, "/api/status")
            page = _request(core.url, "/")
            logo = _request(core.url, "/assets/vexora.svg")
            if status["mode"] != "production" or status["counts"]["catalog"] != 0 or b"VEXORA" not in page or b"<svg" not in logo:
                raise RuntimeError("VEXORA smoke: unexpectedly missing UI or isolated production state")
        finally:
            core.stop()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="VEXORA Desktop")
    parser.add_argument("--demo", action="store_true", help="Запустить отдельную демонстрационную базу")
    parser.add_argument("--hidden", action="store_true", help="Запустить в трее Windows")
    parser.add_argument("--browser", action="store_true", help="Открыть UI в системном браузере")
    parser.add_argument("--smoke-test", action="store_true", help="Проверить пакет без GUI и пользовательских данных")
    parser.add_argument("--embedded-core", action="store_true", help="Фоновое ядро под управлением NEXORA")
    parser.add_argument("--ready-file", type=Path, help="Новый JSON-файл готовности сеанса NEXORA")
    parser.add_argument("--stop-file", type=Path, help="Маркер остановки сеанса NEXORA")
    args = parser.parse_args()
    if args.embedded_core:
        if not args.ready_file or not args.stop_file or args.demo or args.hidden or args.browser or args.smoke_test:
            parser.error("Встроенный режим требует --ready-file и --stop-file без других режимов")
    elif args.ready_file or args.stop_file:
        parser.error("Файлы сеанса доступны только в --embedded-core")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.embedded_core:
        return run_embedded(args.ready_file, args.stop_file)
    if args.smoke_test:
        return test_bundled_core()
    if args.demo:
        os.environ["VEXORA_DEMO"] = "1"
    config = Config.from_env()
    lock = SingleInstance(config.db_path.with_suffix(".desktop.lock"))
    if not lock.claim():
        if not args.hidden:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, "VEXORA уже запущена. Откройте окно из системного трея.", "VEXORA", 0x40)
        return 0
    core = None
    try:
        core = Core(config)
        core.start()
        if WINDOWS and not args.browser:
            WindowsShell(core, args.hidden).run()
        else:
            webbrowser.open(core.url + "/")
            LOG.info("VEXORA: %s · Ctrl+C для остановки", core.url)
            while core.thread.is_alive():
                core.thread.join(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        if core is not None:
            core.stop()
        lock.release()
    return 0


if __name__ == "__main__":
    # PyInstaller and source both import the same analytical core.
    sys.exit(main())
