"""Check a copy of the archive (another drive, a download from the cloud) against manifest.sha256."""
import hashlib
from pathlib import Path

def find_manifest(folder):
    for candidate in (Path(folder) / '_metadata' / 'manifest.sha256', Path(folder) / 'manifest.sha256'):
        if candidate.is_file():
            return candidate

def verify(folder, progress=lambda done, total: None, cancelled=lambda: False):
    """Return (checked, missing, damaged). Each problem is a relative path."""
    folder = Path(folder)
    manifest = find_manifest(folder)
    if not manifest:
        raise FileNotFoundError('manifest.sha256 not found in this folder or its _metadata folder')
    entries = []
    for line in manifest.read_text(encoding='utf8').splitlines():
        sha, _, rel = line.partition('  ')
        if sha and rel:
            entries.append((sha, rel))
    missing, damaged = [], []
    for n, (sha, rel) in enumerate(entries):
        if cancelled():
            break
        path = folder / rel
        try:
            h = hashlib.sha256()
            with path.open('rb') as f:
                for block in iter(lambda: f.read(1 << 20), b''):
                    h.update(block)
            if h.hexdigest() != sha:
                damaged.append(rel)
        except FileNotFoundError:
            missing.append(rel)
        except OSError:
            damaged.append(rel)
        if n % 25 == 0:
            progress(n, len(entries))
    progress(len(entries), len(entries))
    return len(entries), missing, damaged
