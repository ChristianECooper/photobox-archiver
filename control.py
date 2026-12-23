"""Pause, stop, progress and say hooks shared by the engine and the window.

The engine runs on one worker thread (Playwright's sync API is bound to it). The window
sends it requests through this module, and the engine calls point() at safe places.
"""
import queue, threading, time

class Stopped(BaseException):
    """Raised inside the engine when the user presses Stop. Not an Exception, so retry loops let it pass."""

class DriveError(Exception):
    """The folder the photos are saved to stopped answering."""

_stop = threading.Event()
_running = threading.Event()
_running.set()
_commands = queue.Queue()

def reset():
    _stop.clear()
    _running.set()
    while not _commands.empty():
        _commands.get_nowait()

def request_stop():
    _stop.set()
    _running.set()

def set_paused(paused):
    _running.clear() if paused else _running.set()

def paused():
    return not _running.is_set()

def call_on_worker(fn):
    """Queue fn to run on the worker thread at its next safe point."""
    _commands.put(fn)

guard = None
_last_guard = 0.0

def stopped():
    return _stop.is_set()

def point():
    """Safe place to pause or stop. Also runs requests from the window."""
    global _last_guard
    if guard and time.monotonic() - _last_guard > 20:
        _last_guard = time.monotonic()
        guard()
    while True:
        while not _commands.empty():
            try:
                _commands.get_nowait()()
            except Exception:
                pass
        if _stop.is_set():
            raise Stopped
        if _running.is_set():
            return
        time.sleep(0.25)

def sleep(seconds):
    """Sleep in short steps so Pause and Stop stay responsive."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        point()
        time.sleep(min(0.5, max(0, end - time.monotonic())))

def _nothing(kind, **info):
    pass

hook = _nothing

def emit(kind, **info):
    """kind is one of: status, say, inventory, timeline, download, warn, drive."""
    try:
        hook(kind, **info)
    except Exception:
        pass
