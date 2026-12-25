"""Synthetic OS queue tests; no global key registration outside Windows CI."""
import queue
import sys
import threading
import unittest
from vexora.screen_hotkeys import Hotkeys,START_ID,STOP_ID,VK_F9,VK_F10

class Queue:
    def __init__(self,fail=None):
        self.fail=fail
        self.registered=[]
        self.released=[]
        self.messages=queue.Queue()
    def register(self,i,k):
        self.registered.append((i,k))
        return i!=self.fail
    def unregister(self,i):self.released.append(i)
    def next(self):
        try:return self.messages.get_nowait()
        except queue.Empty:return None

class HotkeyTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform=="win32","Win32 registration requires Windows")
    def test_actual_windows_registration_conflict_and_release(self):
        first=Hotkeys(lambda:None,lambda:None)
        first.open()
        try:
            conflict=Hotkeys(lambda:None,lambda:None)
            with self.assertRaises(RuntimeError):conflict.open()
        finally:first.close()
        replacement=Hotkeys(lambda:None,lambda:None)
        replacement.open()
        replacement.close()
        self.assertFalse(replacement.available)

    def test_conflict_releases_first_shortcut(self):
        q=Queue(fail=STOP_ID)
        worker=Hotkeys(lambda:None,lambda:None,lambda:q)
        with self.assertRaises(RuntimeError):worker.open()
        self.assertEqual(q.registered,[(START_ID,VK_F9),(STOP_ID,VK_F10)])
        self.assertEqual(q.released,[START_ID])
        self.assertFalse(worker.available)
    def test_dispatch_and_cleanup(self):
        q=Queue();started=threading.Event();stopped=threading.Event()
        worker=Hotkeys(started.set,stopped.set,lambda:q)
        worker.open()
        try:
            q.messages.put(START_ID)
            self.assertTrue(started.wait(1))
            q.messages.put(STOP_ID)
            self.assertTrue(stopped.wait(1))
        finally:worker.close()
        self.assertEqual(q.released,[START_ID,STOP_ID])
        self.assertFalse(worker.available)
