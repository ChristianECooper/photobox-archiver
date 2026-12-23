"""File-system helpers that make no assumption beyond exFAT: no journal, links, permissions or transactions.

Every write goes to a temporary file in the destination folder, is flushed to the device, read back and compared,
and only then renamed over its target. A crash leaves either the old file or the complete new one, plus at worst
a `.guard-*.tmp` file that the next run removes.
"""
import hashlib, json, os, secrets, shutil, socket, time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TMP_PREFIX = '.guard-'
TMP_SUFFIX = '.tmp'

class WriteVerificationError(OSError):
    pass

class Busy(Exception):
    """Another Archive Guard operation is already running on this archive."""

def now_london():
    """Timestamp in the form `YYYY-MM-DD HH:MM:SS TZ`, Europe/London."""
    return datetime.now(ZoneInfo('Europe/London')).strftime('%Y-%m-%d %H:%M:%S %Z')

def long_path(path):
    """Extended-length form of a path so names beyond 260 characters work on Windows."""
    text = str(Path(path).absolute())
    if os.name == 'nt' and not text.startswith('\\\\?\\') and len(text) > 240:
        text = '\\\\?\\UNC\\' + text[2:] if text.startswith('\\\\') else '\\\\?\\' + text
    return text

def sha256_file(path, block=1 << 20):
    h = hashlib.sha256()
    with open(long_path(path), 'rb') as f:
        for chunk in iter(lambda: f.read(block), b''):
            h.update(chunk)
    return h.hexdigest()

def atomic_write(path, data, verify=True):
    """Write bytes to `path` safely. Raises WriteVerificationError if the read-back differs."""
    path = Path(path)
    os.makedirs(long_path(path.parent), exist_ok=True)
    temp = path.parent / f'{TMP_PREFIX}{secrets.token_hex(6)}{TMP_SUFFIX}'
    try:
        with open(long_path(temp), 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if verify:
            with open(long_path(temp), 'rb') as f:
                if hashlib.sha256(f.read()).digest() != hashlib.sha256(data).digest():
                    raise WriteVerificationError(f'Read-back of {path.name} differs from what was written')
        os.replace(long_path(temp), long_path(path))
    except BaseException:
        try:
            os.unlink(long_path(temp))
        except OSError:
            pass
        raise

def clean_temp_files(folder):
    """Remove leftovers of interrupted writes below `folder`. Returns how many were removed."""
    removed = 0
    for dirpath, _, names in os.walk(long_path(folder)):
        for name in names:
            if name.startswith(TMP_PREFIX) and name.endswith(TMP_SUFFIX):
                try:
                    os.unlink(os.path.join(dirpath, name))
                    removed += 1
                except OSError:
                    pass
    return removed

def cluster_size(path, default=4096):
    """Allocation unit of the volume holding `path` (every file occupies a whole number of these)."""
    if os.name != 'nt':
        return default
    try:
        import ctypes
        probe = Path(path).absolute()
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        sectors, bytes_per_sector = ctypes.c_ulong(), ctypes.c_ulong()
        free, total = ctypes.c_ulong(), ctypes.c_ulong()
        if ctypes.windll.kernel32.GetDiskFreeSpaceW(str(probe.anchor), ctypes.byref(sectors), ctypes.byref(bytes_per_sector),
                                                    ctypes.byref(free), ctypes.byref(total)):
            return sectors.value * bytes_per_sector.value
    except Exception:
        pass
    return default

def free_bytes(path):
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free

def _alive(pid):
    if pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False

class OperationLock:
    """One conflicting operation at a time. A lock left by a dead process is taken over."""

    def __init__(self, path, operation):
        self.path = Path(path)
        self.operation = operation
        self.held = False

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(3):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    owner = json.loads(self.path.read_text(encoding='utf8'))
                except (OSError, ValueError):
                    owner = {}
                if _alive(int(owner.get('pid', 0))) and owner.get('host') == socket.gethostname():
                    raise Busy(f'{owner.get("operation", "another operation")} is already running '
                               f'(started {owner.get("started", "?")})')
                try:
                    self.path.unlink()
                except OSError:
                    pass
                continue
            with os.fdopen(fd, 'w', encoding='utf8') as f:
                json.dump(dict(pid=os.getpid(), host=socket.gethostname(), operation=self.operation,
                               started=now_london()), f)
                f.flush()
                os.fsync(f.fileno())
            self.held = True
            return self
        raise Busy('Could not take the operation lock')

    def __exit__(self, *exc):
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.held = False
