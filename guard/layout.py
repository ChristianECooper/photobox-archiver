r"""Where things live: the archive being protected and the parallel `_protection` tree beside it.

    <archive>\
        Photos\ ...                      untouched originals
        _protection\
            data\<mirrored folders>\      one `<name>.par2` per image and one `_directory.manifest` per folder
            archive\                      redundant archive-level manifests
            state\                        configuration, progress checkpoint, operation lock
            quarantine\                   damaged originals set aside by recovery, and recovery staging
            logs\
            tools\Primary|Backup1|Backup2\
        encode.bat  validate.bat  recover.bat  repair-tools.bat
"""
import json, os
from dataclasses import dataclass, asdict, fields
from pathlib import Path
from .fsutil import long_path, atomic_write

PROTECTION = '_protection'
DIRECTORY_MANIFEST = '_directory.manifest'
ALWAYS_SKIP = {'$recycle.bin', 'system volume information', '_metadata', PROTECTION.lower()}

@dataclass
class Config:
    extensions: tuple = ('jpg', 'jpeg', 'png')
    include_albums: bool = False
    slice_size: int = 65536
    redundancy: float = 10.0
    min_recovery_blocks: int = 1
    workers: int = 3
    max_file_mb: int = 256

    def normalised(self):
        self.extensions = tuple(e.lower().lstrip('.') for e in self.extensions)
        return self

class Layout:
    def __init__(self, root, config=None):
        self.root = Path(root)
        self.protection = self.root / PROTECTION
        self.data = self.protection / 'data'
        self.archive = self.protection / 'archive'
        self.state = self.protection / 'state'
        self.quarantine = self.protection / 'quarantine'
        self.logs = self.protection / 'logs'
        self.tools = self.protection / 'tools'
        self.config_path = self.state / 'config.json'
        self.lock_path = self.state / 'operation.lock'
        self.checkpoint_path = self.state / 'checkpoint.json'
        self.config = (config or self.load_config()).normalised()

    # ---- configuration ----
    def load_config(self):
        try:
            raw = json.loads(self.config_path.read_text(encoding='utf8'))
            known = {f.name for f in fields(Config)}
            return Config(**{k: (tuple(v) if k == 'extensions' else v) for k, v in raw.items() if k in known})
        except (OSError, ValueError):
            return Config()

    def save_config(self):
        raw = asdict(self.config)
        raw['extensions'] = list(raw['extensions'])
        atomic_write(self.config_path, json.dumps(raw, indent=2).encode('utf8'))

    # ---- paths ----
    def par2_path(self, rel):
        rel = Path(rel)
        return self.data / rel.parent / (rel.name + '.par2')

    def manifest_path(self, rel_dir):
        return self.data / Path(rel_dir) / DIRECTORY_MANIFEST

    def original(self, rel):
        return self.root / rel

    # ---- traversal ----
    def excluded_dir(self, name, top_level):
        low = name.lower()
        if low in ALWAYS_SKIP or low.startswith('.') or low.startswith('_'):
            return True
        if top_level and low == 'albums' and not self.config.include_albums:
            return True
        return False

    def is_protected_name(self, name):
        low = name.lower()
        if low.startswith('.guard-') or low.endswith('.part') or '.' not in low:
            return False
        return low.rpartition('.')[2] in self.config.extensions

    def images(self):
        """All protected files as sorted (relative posix path, size) pairs. Deterministic order."""
        found = []
        def walk(directory, rel, top):
            try:
                entries = sorted(os.scandir(long_path(directory)), key=lambda e: e.name.lower())
            except OSError:
                raise
            for e in entries:
                if e.is_dir(follow_symlinks=False):
                    if not self.excluded_dir(e.name, top):
                        walk(os.path.join(directory, e.name), rel + [e.name], False)
                elif e.is_file(follow_symlinks=False) and self.is_protected_name(e.name):
                    found.append(('/'.join(rel + [e.name]), e.stat().st_size))
        walk(str(self.root), [], True)
        return found

    def by_directory(self, images=None):
        """Group images by folder: {relative folder: [(name, size), ...]}, folders in sorted order."""
        groups = {}
        for rel, size in (images if images is not None else self.images()):
            folder, _, name = rel.rpartition('/')
            groups.setdefault(folder, []).append((name, size))
        return dict(sorted(groups.items(), key=lambda kv: kv[0].lower()))
