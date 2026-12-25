"""Opt-in Windows shortcuts to start/stop *read-only* screen monitoring.

Uses OS hotkey registrations, not keyboard hooks, key-state polling, input
simulation or game client calls. A conflict fails closed and releases all
registrations. The caller owns explicit confirmation and foreground checks.
"""
from __future__ import annotations

import sys
import threading

START_ID,STOP_ID = 0x5A01,0x5A02
WM_HOTKEY = 0x0312
MOD_CONTROL_SHIFT_NOREPEAT = 0x0002 | 0x0004 | 0x4000
VK_F9,VK_F10 = 0x78,0x79


class WindowsHotkeyQueue:
    def __init__(self):
        if sys.platform != "win32":
            raise RuntimeError("unsupported")
        import ctypes
        from ctypes import wintypes
        self.ct,self.wt = ctypes,wintypes
        self.user = ctypes.WinDLL("user32",use_last_error=True)
        self.user.RegisterHotKey.argtypes = [wintypes.HWND,ctypes.c_int,wintypes.UINT,wintypes.UINT]
        self.user.RegisterHotKey.restype = wintypes.BOOL
        self.user.UnregisterHotKey.argtypes = [wintypes.HWND,ctypes.c_int]
        self.user.UnregisterHotKey.restype = wintypes.BOOL
        self.user.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG),wintypes.HWND,wintypes.UINT,wintypes.UINT,wintypes.UINT]
        self.user.PeekMessageW.restype = wintypes.BOOL
        self.msg = wintypes.MSG()

    def register(self,identifier,key):
        return bool(self.user.RegisterHotKey(None,identifier,MOD_CONTROL_SHIFT_NOREPEAT,key))

    def unregister(self,identifier):
        self.user.UnregisterHotKey(None,identifier)

    def next(self):
        if self.user.PeekMessageW(self.ct.byref(self.msg),None,WM_HOTKEY,WM_HOTKEY,1):
            return self.msg.wParam
        return None


class Hotkeys:
    def __init__(self,on_start,on_stop,queue_factory=WindowsHotkeyQueue):
        self.on_start,self.on_stop = on_start,on_stop
        self.queue_factory = queue_factory
        self.ready,self.halt = threading.Event(),threading.Event()
        self.available = False
        self.thread = threading.Thread(target=self._run,daemon=True,name="vexora-monitor-hotkeys")

    def open(self):
        self.thread.start()
        if not self.ready.wait(2) or not self.available:
            self.close()
            raise RuntimeError("hotkeys unavailable")

    def _run(self):
        registered=[]
        queue=None
        try:
            queue=self.queue_factory()
            for identifier,key in ((START_ID,VK_F9),(STOP_ID,VK_F10)):
                if not queue.register(identifier,key):
                    return
                registered.append(identifier)
            self.available=True
            self.ready.set()
            while not self.halt.wait(.05):
                action=queue.next()
                if self.halt.is_set():
                    break
                try:
                    if action==START_ID:self.on_start()
                    elif action==STOP_ID:self.on_stop()
                except (OSError,RuntimeError):
                    # No action on a conflicted/invalid/closed game session.
                    continue
        except (OSError,RuntimeError):
            pass
        finally:
            self.available=False
            if queue:
                for identifier in registered:
                    queue.unregister(identifier)
            self.ready.set()

    def close(self):
        self.halt.set()
        if self.thread.is_alive():self.thread.join(3)
