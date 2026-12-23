"""Protect photos while they are being downloaded, instead of in a long pass afterwards.

A LiveProtector owns one background thread. The downloader calls `submit(path)` for every photo it has saved and
verified; the thread builds and writes the recovery data in the gaps while the next photo is downloading (about
four seconds each, against a fraction of a second to protect one).

Safety rules:
  * Protection problems never stop or slow the download. A photo that cannot be protected now is counted as
    deferred and the final `provision` pass (which is incremental) protects it.
  * A photo is protected only after `lag` newer photos have been saved, because the downloader re-checks its
    most recent files and may set one aside; recovery data must not be made for a file that then disappears.
  * Primary is installed before the first photo, Backup1 once half the photos are protected, Backup2 at the end
    by `provision`, so the three installations still land at different times.
  * The operation lock is held while running, so no other Archive Guard operation can touch the archive.
"""
import queue, threading, time
from collections import deque
from pathlib import Path
from . import provision as prov
from .engine import Guard, Cancelled
from .fsutil import OperationLock
from .layout import Layout

LAG = 25            # photos kept back (the downloader re-checks the latest 10)
BATCH = 10          # photos protected between manifest writes
IDLE_FLUSH = 20     # seconds without new photos before a partial batch is written

class LiveProtector:
    def __init__(self, root, template, config=None, total=0, progress=None, cancel=None, log=None, lag=LAG,
                 install_tools=True):
        self.root = Path(root)
        self.template = template
        self.total = total
        self.lag = lag
        self.install_tools = install_tools
        self.layout = Layout(self.root, config)
        self.say = log or (lambda text: None)
        self.guard = Guard(self.root, self.layout.config, progress=progress or (lambda **kw: None),
                           cancel=cancel, log=self.say)
        self.lock = OperationLock(self.layout.lock_path, 'live protection')
        self.pending = deque()           # saved, waiting out the lag
        self.ready = queue.Queue()       # released to the thread
        self.manifests = {}
        self.state = {}
        self.protected = 0
        self.deferred = []
        self.failed = None
        self.thread = None
        self._submitted = 0

    # ---- lifecycle -----------------------------------------------------------------------------
    def start(self):
        self.lock.__enter__()
        try:
            self.layout.state.mkdir(parents=True, exist_ok=True)
            if not self.layout.config_path.exists():
                self.layout.save_config()
            self.state = prov.provision_state(self.layout)
            if self.install_tools:
                prov.install_tools(self.layout, self.guard, self.template, self.state, 'Primary', self.say)
                prov.write_launchers(self.root)
        except BaseException:
            self.lock.__exit__()
            raise
        self.thread = threading.Thread(target=self._run, name='live-protection', daemon=True)
        self.thread.start()
        return self

    def submit(self, rel):
        """Called by the downloader with a saved photo's path relative to the archive root."""
        rel = str(rel).replace('\\', '/')
        self.pending.append(rel)
        self._submitted += 1
        while len(self.pending) > self.lag:
            self.ready.put(self.pending.popleft())

    def close(self):
        """Protect everything still waiting, stop the thread, release the lock. Returns a summary."""
        if self.thread is None:
            return self.summary()
        while self.pending:
            self.ready.put(self.pending.popleft())
        self.ready.put(None)
        self.thread.join()
        self.thread = None
        self.lock.__exit__()
        return self.summary()

    def summary(self):
        return dict(protected=self.protected, deferred=len(self.deferred), failed=self.failed)

    # ---- the thread ----------------------------------------------------------------------------
    def _run(self):
        batch = []
        last = time.monotonic()
        while True:
            try:
                item = self.ready.get(timeout=1)
            except queue.Empty:
                if batch and time.monotonic() - last > IDLE_FLUSH:
                    self._protect(batch)
                    batch = []
                continue
            if item is None:
                break
            batch.append(item)
            if len(batch) >= BATCH:
                self._protect(batch)
                batch = []
                last = time.monotonic()
        if batch:
            self._protect(batch)

    def _protect(self, batch):
        try:
            done, deferred = self.guard.protect_new(batch, self.manifests)
        except Cancelled:
            self.deferred.extend(batch)
            return
        except Exception as error:               # nothing here may disturb the download
            self.failed = f'{type(error).__name__}: {error}'
            self.say(f'WARNING live protection: {self.failed}')
            self.deferred.extend(batch)
            return
        self.protected += len(done)
        self.deferred.extend(deferred)
        if self.install_tools and self.total and not self.state.get('Backup1') and self.protected * 2 >= self.total:
            try:
                prov.install_tools(self.layout, self.guard, self.template, self.state, 'Backup1', self.say)
            except Exception as error:
                self.say(f'WARNING Backup1 will be installed at the end instead: {error}')
