"""
Background work for the window: one QThread per job, results back as signals.

Every network or subprocess call happens here, never on the UI thread, so the
window stays responsive while a 60 second trace runs and the tool's lines can be
shown as they arrive. Each job is a plain function given callbacks; the
function knows nothing about Qt.

Quitting: the window's Controller owns every Task (Task(job, controller)), and
on quit it abandons them all and waits (Controller.shutdown). An abandoned job
stops at its next chance and emits nothing. A Qt thread object that is
destroyed while its thread still runs aborts the process ("QThread: Destroyed
while thread is still running"), so the app never lets that happen: if a job
cannot finish in time, run_gui leaves through exit_now() before Python's
finalization destroys anything.
"""
from __future__ import annotations

import os
import sys
import threading
import traceback

from PySide6.QtCore import QThread, Signal

from routemap.cancel import POLL, Cancelled, run_async, wait_future

__all__ = ["POLL", "Cancelled", "Task", "exit_now", "run_async", "wait_future"]


class Task(QThread):
    line = Signal(str)                    # one line of tool output
    progress = Signal(str, str, str)      # source, state, detail
    hop = Signal(object)                  # the route so far, after a hop was placed
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, job, parent=None):
        super().__init__(parent)
        self.job = job
        self.cancel = threading.Event()       # Stop: the job ends early and keeps what it has
        self.abandoned = threading.Event()    # quit: the job ends now; nothing is emitted
        self.result = None                    # the job's return value, kept for Controller.shutdown

    def run(self):
        try:
            result = self.job(on_line=self._emit(self.line),
                              on_progress=lambda s, st, d=None: self._emit(self.progress)(s, st, d or ""),
                              cancel=self.cancel, on_hop=self._emit(self.hop), abandon=self.abandoned)
        except Exception as exc:  # noqa: BLE001 - every failure reaches the UI as text
            if self.abandoned.is_set():
                return
            message = getattr(exc, "message", None) or str(exc) or exc.__class__.__name__
            if not isinstance(exc, (ValueError, RuntimeError, OSError)):
                traceback.print_exc()
            self.failed.emit(message)
            return
        self.result = result
        if not self.abandoned.is_set():
            self.succeeded.emit(result)

    def _emit(self, signal):
        def emit(*args):
            if not self.abandoned.is_set():
                signal.emit(*args)
        return emit

    def stop(self):
        self.cancel.set()

    def abandon(self):
        self.abandoned.set()
        self.cancel.set()


def exit_now(code: int) -> None:
    """Leave the process at once with *code*, without Python's finalization.

    Used only when a job is still running after Controller.shutdown waited for
    it: finalization would destroy its running QThread and Qt would abort. The
    settings were saved before; logs and output are flushed here. On Windows
    the process ends through TerminateProcess, elsewhere through _exit(2)."""
    import logging
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # noqa: BLE001 - a closed stream (windowed build) is fine
            pass
    if sys.platform == "win32":
        # os._exit ends through ExitProcess, which still runs every DLL's detach
        # code; Qt's then tears down under the running job and crashes
        # (0xC0000005, CI 9 Dec 2026). TerminateProcess ends at once with *code*.
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel32.TerminateProcess.restype = wintypes.BOOL
        kernel32.TerminateProcess(kernel32.GetCurrentProcess(), code & 0xFFFFFFFF)
    os._exit(code)
