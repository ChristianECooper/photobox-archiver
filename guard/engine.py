"""Encode, validate and recover: the three operations behind encode.bat, validate.bat and recover.bat.

Principles: original images are only ever read (recovery replaces a damaged original, after verification, and keeps
the damaged file in quarantine); established checksums are never replaced; validation changes nothing;
every write is staged, flushed, read back and renamed; progress is persisted so an interrupted run resumes.
"""
import json, os, shutil, time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from . import manifest as mf, par2, worker
from .fsutil import (OperationLock, atomic_write, clean_temp_files, cluster_size, free_bytes, long_path,
                     now_london, sha256_file)
from .layout import Layout, DIRECTORY_MANIFEST

MASTER_COPIES = 3
MANIFEST_SLICE = 4096

class Cancelled(Exception):
    pass

# Report categories ------------------------------------------------------------------------------------
HEALTHY = 'healthy'
UNPROTECTED = 'unprotected'
CORRUPTED = 'corrupted'
MISSING = 'missing'
PROTECTION_CORRUPTED = 'protection-corrupted'
PROTECTION_MISSING = 'protection-missing'
UNTRUSTED = 'untrusted-manifest'
PRE_EXISTING = 'pre-existing-corruption'
ORPHAN = 'orphan-protection'
RECOVERABLE = 'recoverable'
UNRECOVERABLE = 'unrecoverable'

@dataclass
class Item:
    category: str
    rel: str
    detail: str = ''

@dataclass
class Report:
    counts: Counter = field(default_factory=Counter)
    items: list = field(default_factory=list)
    protection_bytes: int = 0
    original_bytes: int = 0
    recovery_bytes: int = 0

    def add(self, category, rel='', detail=''):
        self.counts[category] += 1
        if category != HEALTHY:
            self.items.append(Item(category, rel, detail))

    @property
    def clean(self):
        return not any(v for k, v in self.counts.items() if k != HEALTHY)

    def text(self):
        order = [HEALTHY, UNPROTECTED, CORRUPTED, MISSING, RECOVERABLE, UNRECOVERABLE, PRE_EXISTING,
                 PROTECTION_CORRUPTED, PROTECTION_MISSING, UNTRUSTED, ORPHAN]
        lines = [f'{k}: {self.counts[k]}' for k in order if self.counts[k]]
        return '\n'.join(lines) if lines else 'nothing to report'

class Guard:
    def __init__(self, root, config=None, progress=None, cancel=None, log=None):
        self.layout = Layout(root, config)
        self.root = self.layout.root
        self._progress = progress or (lambda **kw: None)
        self._cancel = cancel or (lambda: False)
        self._log_sink = log
        self._quiet = False
        self.milestones = []          # [(fraction of anticipated protection bytes written, callable)] for staged provisioning
        self.anticipated_protection = None

    # ---- plumbing ----
    def log(self, text):
        line = f'{now_london()} {text}'
        if self._log_sink:
            self._log_sink(line)
        if self._quiet:
            return
        try:
            self.layout.logs.mkdir(parents=True, exist_ok=True)
            with open(long_path(self.layout.logs / 'guard.log'), 'a', encoding='utf8') as f:
                f.write(line + '\n')
        except OSError:
            pass

    def retrying(self, action, what, waits=(5, 15, 45)):
        """Run a write that may hit a transient drive error (USB resets, retries). Waits and tries again before giving up."""
        for attempt, wait in enumerate((0,) + tuple(waits)):
            if wait:
                self.log(f'Write problem on {what}; waiting {wait}s before retrying')
                end = time.monotonic() + wait
                while time.monotonic() < end:
                    self.check_cancel()
                    time.sleep(0.5)
            try:
                return action()
            except OSError as error:
                if attempt == len(waits):
                    raise
                self.log(f'WARNING {what}: {error}')

    def check_cancel(self):
        if self._cancel():
            raise Cancelled()

    def progress(self, **kw):
        self._progress(**kw)

    def save_checkpoint(self, **kw):
        try:
            current = json.loads(self.layout.checkpoint_path.read_text(encoding='utf8'))
        except (OSError, ValueError):
            current = {}
        current.update(kw, updated=now_london())
        atomic_write(self.layout.checkpoint_path, json.dumps(current, indent=1).encode('utf8'))

    def checkpoint(self):
        try:
            return json.loads(self.layout.checkpoint_path.read_text(encoding='utf8'))
        except (OSError, ValueError):
            return {}

    # ---- manifests and masters ----
    def read_manifest(self, directory):
        """(Manifest or None, status) where status is ok | missing | untrusted."""
        path = self.layout.manifest_path(directory)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return None, 'missing'
        except OSError:
            return None, 'untrusted'
        m = mf.loads(data)
        if m.directory != directory:
            m.trusted = False
            m.problems.append('Directory name inside the manifest does not match its location')
        return m, ('ok' if m.trusted else 'untrusted')

    def write_manifest(self, m):
        data = mf.dumps(m)
        atomic_write(self.layout.manifest_path(m.directory), data)
        blob, _ = par2.build_bytes(data, DIRECTORY_MANIFEST, MANIFEST_SLICE, 100, 2)
        atomic_write(self.layout.manifest_path(m.directory).with_name(DIRECTORY_MANIFEST + '.par2'), blob)
        return mf.sha256_of(data)

    def master_paths(self):
        return [self.layout.archive / f'master-{n}.manifest' for n in range(1, MASTER_COPIES + 1)]

    def read_masters(self):
        """Valid master copies as a list of (path, Master). Copies that fail their footer are excluded."""
        good, bad = [], []
        for path in self.master_paths():
            try:
                master = mf.loads_master(path.read_bytes())
            except OSError:
                bad.append((path, 'missing'))
                continue
            (good if master.trusted else bad).append((path, master) if master.trusted else (path, 'damaged'))
        return good, bad

    @staticmethod
    def master_signature(m):
        return (tuple(sorted(m.directories.items())),
                tuple(sorted((r, e.sha, e.size, e.mtime_ns, e.flag) for r, e in m.files.items())))

    def consensus_master(self):
        """The master content most valid copies agree on (ties go to the most recent), or None."""
        good, _ = self.read_masters()
        if not good:
            return None
        votes = Counter(self.master_signature(m) for _, m in good)
        best = max(votes.values())
        candidates = [m for _, m in good if votes[self.master_signature(m)] == best]
        return max(candidates, key=lambda m: m.created)

    def masters_current(self, manifests):
        """True if all copies are intact and already say exactly what `manifests` would produce."""
        good, bad = self.read_masters()
        if bad or len(good) != MASTER_COPIES:
            return False
        fresh = mf.loads_master(mf.dumps_master('', manifests))
        return all(self.master_signature(m) == self.master_signature(fresh) for _, m in good)

    def write_masters(self, manifests, which=None, force=False):
        """Write master copies. `manifests` maps directory -> (Manifest, sha). `which` selects copy numbers (1-based).
        Nothing is rewritten when the copies already say the same thing."""
        if not force and not which and self.masters_current(manifests):
            return []
        data = mf.dumps_master(now_london(), manifests)
        blob, _ = par2.build_bytes(data, 'master.manifest', 4096 if len(data) < 1_000_000 else 65536, 100, 2)
        written = []
        for n, path in enumerate(self.master_paths(), 1):
            if which and n not in which:
                continue
            atomic_write(path, data)
            atomic_write(path.with_name(path.name + '.par2'), blob)
            written.append(path)
        return written

    def load_all_manifests(self):
        """{directory: (Manifest, sha)} for every directory manifest currently on disk, trusted or not."""
        found = {}
        base = self.layout.data
        for dirpath, _, names in os.walk(long_path(base)):
            if DIRECTORY_MANIFEST in names:
                rel = Path(dirpath[len(long_path(base)):].lstrip('\\/')).as_posix()
                rel = '' if rel == '.' else rel
                m, status = self.read_manifest(rel)
                if m is not None:
                    found[rel] = (m, mf.sha256_of(self.layout.manifest_path(rel).read_bytes()), status)
        return found

    # =========================================================================================================
    # ENCODE
    # =========================================================================================================
    def encode(self, dry_run=False, deep=False, limit=None):
        """Protect every image that is not yet protected. Never rebaselines a changed or damaged image."""
        report = Report()
        self._quiet = dry_run
        if not dry_run:
            self.layout.state.mkdir(parents=True, exist_ok=True)
        cfg = self.layout.config
        lock = OperationLock(self.layout.lock_path, 'encode') if not dry_run else None
        try:
            if lock:
                lock.__enter__()
            if not dry_run:
                if not self.layout.config_path.exists():
                    self.layout.save_config()
                removed = clean_temp_files(self.layout.protection)
                if removed:
                    self.log(f'Removed {removed} leftover temporary files from an interrupted run')
            self.progress(stage='Scanning the archive', done=0, total=0)
            images = self.layout.images()
            groups = self.layout.by_directory(images)
            report.original_bytes = sum(s for _, s in images)
            master = self.consensus_master()
            work = []       # (directory, name, size, expect_sha or None)
            existing = {}
            for directory, files in groups.items():
                m, status = self.read_manifest(directory)
                if status == 'untrusted':
                    report.add(UNTRUSTED, directory, '; '.join(m.problems) if m else 'unreadable manifest')
                    continue
                m = m or mf.Manifest(directory=directory, created=now_london())
                existing[directory] = m
                for name, size in files:
                    rel = f'{directory}/{name}' if directory else name
                    entry = m.entries.get(name)
                    par2_path = self.layout.par2_path(rel)
                    if entry is None:
                        work.append((directory, name, size, None))
                    elif entry.size != size:
                        report.add(CORRUPTED, rel, f'size {size} differs from baseline {entry.size}; not rebaselined')
                    elif not par2_path.exists():
                        work.append((directory, name, size, entry.sha))
                    elif deep:
                        work.append((directory, name, size, entry.sha))
                    else:
                        report.add(HEALTHY, rel)
            if limit:
                work = work[:limit]
            total_bytes = sum(w[2] for w in work)
            self.log(f'Encode: {len(images)} images, {len(work)} to protect ({total_bytes / 1e9:.2f} GB)'
                     f'{" (dry run)" if dry_run else ""}')
            if dry_run:
                for directory, name, size, expect in work:
                    report.add(UNPROTECTED, f'{directory}/{name}' if directory else name, 'would be protected')
                return report
            estimate = self.estimate_protection([w[2] for w in work])[1]
            if free_bytes(self.root) < estimate * 1.1 + 200_000_000:
                raise OSError(f'Not enough free space: about {estimate / 1e9:.1f} GB of protection data is needed')
            self.save_checkpoint(stage='encode', total=len(work), bytes_total=total_bytes, started=now_london())
            self._run_work(work, existing, report, total_bytes)
            # Directory manifests and masters
            manifests = {}
            for directory, m in existing.items():
                if directory in groups:
                    manifests[directory] = (m, mf.sha256_of(self.layout.manifest_path(directory).read_bytes())
                                            if self.layout.manifest_path(directory).exists() else None)
            manifests = {d: v for d, v in manifests.items() if v[1]}
            self.write_masters(manifests)
            self.save_checkpoint(stage='encode-complete', finished=now_london())
            return report
        finally:
            if lock:
                lock.__exit__()

    def _run_work(self, work, existing, report, total_bytes):
        cfg = self.layout.config
        max_bytes = cfg.max_file_mb * 1048576
        started = time.monotonic()
        done_bytes = 0
        files_done = 0
        dirty = {}
        since = {}
        milestones = sorted(self.milestones, key=lambda x: x[0])
        base_written = self.protection_bytes_on_disk()
        anticipated = self.anticipated_protection or self.estimate_protection([w[2] for w in work])[0]

        def fire_milestones():
            """Run staged actions once enough protection data has been written, measured in bytes on disk."""
            while milestones and base_written + report.recovery_bytes >= milestones[0][0] * anticipated:
                fraction, action = milestones.pop(0)
                for d in list(dirty):
                    flush(d)
                action()
        pending_directories = Counter(w[0] for w in work)

        def flush(directory):
            m = existing[directory]
            sha = self.write_manifest(m)
            dirty.pop(directory, None)
            return sha

        def handle(item, result):
            nonlocal done_bytes, files_done
            directory, name, size, expect = item
            rel = f'{directory}/{name}' if directory else name
            m = existing[directory]
            if 'error' in result:
                if result.get('io'):
                    raise OSError(result['error'])
                report.add(CORRUPTED if 'changed' in result['error'] else UNPROTECTED, rel, result['error'])
                self.log(f'WARNING {rel}: {result["error"]}')
            elif result.get('mismatch'):
                report.add(CORRUPTED, rel, 'differs from its established checksum; protection not rebuilt')
                self.log(f'WARNING {rel}: differs from established checksum')
            else:
                self.store_protection(directory, name, result, m, expect)
                if expect is None:
                    dirty[directory] = True
                if result['flag'] == 'undecodable':
                    report.add(PRE_EXISTING, rel, 'does not decode; protected as found')
                report.add(HEALTHY, rel)
                report.recovery_bytes += result['info']['par2_bytes']
            done_bytes += size
            files_done += 1
            pending_directories[directory] -= 1
            since[directory] = since.get(directory, 0) + 1
            if directory in dirty and (pending_directories[directory] == 0 or since[directory] >= 25):
                flush(directory)
                since[directory] = 0
            self._tick(done_bytes, total_bytes, started, report, rel, len(work), files_done)
            fire_milestones()

        fire_milestones()                      # a threshold may already be met when a run resumes
        args = lambda d, n, s, e: (str(self.root / d / n) if d else str(self.root / n), n, cfg.slice_size,
                                   cfg.redundancy, cfg.min_recovery_blocks, max_bytes, e)
        try:
            if cfg.workers <= 1 or len(work) < 4:
                for item in work:
                    self.check_cancel()
                    handle(item, worker.protect(*args(*item)))
            else:
                with ProcessPoolExecutor(max_workers=cfg.workers) as pool:
                    futures = []
                    it = iter(work)
                    window = cfg.workers * 2
                    def submit():
                        item = next(it, None)
                        if item is not None:
                            futures.append((item, pool.submit(worker.protect, *args(*item))))
                    for _ in range(window):
                        submit()
                    while futures:
                        self.check_cancel()
                        item, fut = futures.pop(0)
                        handle(item, fut.result())
                        submit()
        finally:
            for d in list(dirty):
                try:
                    flush(d)
                except OSError:
                    pass

    def store_protection(self, directory, name, result, m, expect=None):
        """Write one image's verified recovery data, read it back, and record the image in its directory manifest.

        The manifest object is updated in memory; the caller writes it (`write_manifest`) when it chooses.
        """
        rel = f'{directory}/{name}' if directory else name
        par2_path = self.layout.par2_path(rel)
        self.retrying(lambda: atomic_write(par2_path, result['par2']), rel)
        back = par2.parse(par2_path.read_bytes())
        if not back.complete or back.length != result['size'] or back.name != name:
            raise OSError(f'Recovery data for {rel} failed read-back validation')
        if expect is None:
            m.add(mf.Entry(name, result['size'], result['mtime_ns'], result['flag'], result['sha']))

    def protect_new(self, rels, manifests):
        """Protect images that have just been saved, one at a time, in this process. Used while downloading.

        `rels` are paths relative to the archive root. `manifests` is a dict the caller keeps between calls
        ({directory: Manifest}); touched manifests are written before returning. Returns (protected, deferred):
        files that could not be protected now are left for the next `encode`, which finds them by itself.
        """
        cfg = self.layout.config
        max_bytes = cfg.max_file_mb * 1048576
        protected, deferred, touched = [], [], set()
        try:
            self._protect_each(rels, manifests, max_bytes, protected, deferred, touched)
        finally:
            self._write_touched(manifests, touched, protected, deferred)
        return protected, deferred

    def _protect_each(self, rels, manifests, max_bytes, protected, deferred, touched):
        cfg = self.layout.config
        for rel in rels:
            self.check_cancel()
            directory, _, name = rel.rpartition('/')
            try:
                m = manifests.get(directory)
                if m is None:
                    m, status = self.read_manifest(directory)
                    if status == 'untrusted':
                        deferred.append(rel)
                        continue
                    m = m or mf.Manifest(directory=directory, created=now_london())
                    manifests[directory] = m
                path = self.root / directory / name if directory else self.root / name
                if name in m.entries:
                    if not self.layout.par2_path(rel).exists():
                        deferred.append(rel)        # recovery data lost for a known image: `encode` rebuilds it safely
                    continue
                result = worker.protect(str(path), name, cfg.slice_size, cfg.redundancy, cfg.min_recovery_blocks,
                                        max_bytes, None)
                if 'error' in result or result.get('mismatch'):
                    self.log(f'WARNING {rel}: {result.get("error", "differs from its established checksum")}')
                    deferred.append(rel)
                    continue
                self.store_protection(directory, name, result, m)
                touched.add(directory)
                protected.append((rel, result['info']['par2_bytes']))
            except OSError as error:
                self.log(f'WARNING {rel}: {error}')
                deferred.append(rel)

    def _write_touched(self, manifests, touched, protected, deferred):
        for directory in touched:
            try:
                self.write_manifest(manifests[directory])
            except OSError as error:
                self.log(f'WARNING manifest for {directory or "the top folder"}: {error}')
                manifests.pop(directory, None)
                deferred.extend(r for r, _ in protected if r.rpartition('/')[0] == directory)
                protected[:] = [(r, b) for r, b in protected if r.rpartition('/')[0] != directory]

    def estimate_protection(self, sizes):
        """(bytes of recovery data, bytes they occupy on disk) for images of the given sizes, from the PAR2 layout."""
        cfg = self.layout.config
        cluster = cluster_size(self.root)
        data = on_disk = 0
        for size in sizes:
            blocks = max(1, -(-size // cfg.slice_size))
            recovery = par2.recovery_count(blocks, cfg.redundancy, cfg.min_recovery_blocks)
            blob = recovery * (cfg.slice_size + 68) + 4 * 1500 + blocks * 20
            data += blob
            on_disk += -(-blob // cluster) * cluster
        return data, on_disk

    def protection_bytes_on_disk(self):
        """Bytes of recovery data already written for images (file sizes only; nothing is read)."""
        total = 0
        for dirpath, _, names in os.walk(long_path(self.layout.data)):
            for n in names:
                if n.endswith('.par2') and not n.startswith(DIRECTORY_MANIFEST):
                    try:
                        total += os.stat(os.path.join(dirpath, n)).st_size
                    except OSError:
                        pass
        return total

    def _tick(self, done_bytes, total_bytes, started, report, rel, files_total=None, files_done=None):
        elapsed = max(time.monotonic() - started, 1e-6)
        rate = done_bytes / elapsed
        self.progress(stage='Protecting images', done=sum(report.counts.values()) if files_done is None else files_done, total=files_total,
                      bytes_done=done_bytes, bytes_total=total_bytes, rate=rate,
                      eta=(total_bytes - done_bytes) / rate if rate else None, current=rel,
                      warnings=report.counts[UNPROTECTED] + report.counts[CORRUPTED],
                      overhead=report.recovery_bytes)

    # =========================================================================================================
    # VALIDATE (read only)
    # =========================================================================================================
    def validate(self, deep=True):
        report = Report()
        cfg = self.layout.config
        images = self.layout.images()
        groups = self.layout.by_directory(images)
        report.original_bytes = sum(s for _, s in images)
        manifests = self.load_all_manifests()
        good, bad_masters = self.read_masters()
        master = self.consensus_master()
        self.check_masters(report, good, bad_masters)
        directories = sorted(set(groups) | set(manifests) | (set(master.directories) if master else set()), key=str.lower)
        total_files = len(images)
        started = time.monotonic()
        done_bytes = 0
        seen = 0
        for directory in directories:
            self.check_cancel()
            entry = manifests.get(directory)
            m, status = (entry[0], 'ok' if entry[0].trusted else 'untrusted') if entry else (None, 'missing')
            files = dict(groups.get(directory, []))
            label = f'{directory}/{DIRECTORY_MANIFEST}' if directory else DIRECTORY_MANIFEST
            from_master = self.manifest_from_master(master, directory)
            if status == 'ok' and master and not self.agrees_with_master(m, directory, master):
                status = 'disagrees'
            if status != 'ok':
                if status == 'missing':
                    report.add(PROTECTION_MISSING, label, 'folder manifest is missing')
                else:
                    reason = '; '.join(m.problems) if not m.trusted else 'disagrees with the archive-level manifests'
                    report.add(UNTRUSTED, label, reason)
                if from_master is None:
                    for name in files:
                        rel = f'{directory}/{name}' if directory else name
                        report.add(UNPROTECTED, rel, 'folder manifest cannot be trusted')
                        seen += 1
                    continue
                m = from_master                      # validate against the archive-level record instead
            elif not self.layout.manifest_path(directory).with_name(DIRECTORY_MANIFEST + '.par2').exists():
                report.add(PROTECTION_MISSING, label + '.par2', 'recovery data for the manifest is missing')
            for name, e in sorted(m.entries.items(), key=lambda kv: kv[0].lower()):
                rel = f'{directory}/{name}' if directory else name
                seen += 1
                path = self.root / rel
                par_path = self.layout.par2_path(rel)
                ps, par_state = self.read_par2(par_path)
                if e.flag == 'undecodable':
                    report.add(PRE_EXISTING, rel, 'was already damaged when first recorded')
                if par_state == 'missing':
                    report.add(PROTECTION_MISSING, rel, 'recovery data missing')
                elif par_state == 'damaged':
                    report.add(PROTECTION_CORRUPTED, rel, 'recovery data damaged or incomplete')
                else:
                    report.protection_bytes += par_path.stat().st_size
                try:
                    st = os.stat(long_path(path))
                except FileNotFoundError:
                    st = None
                except OSError as error:
                    report.add(CORRUPTED, rel, f'unreadable: {error}')
                    continue
                if st is None:
                    self.classify_loss(report, MISSING, rel, ps, None, entry=e)
                    continue
                if st.st_size != e.size:
                    self.classify_loss(report, CORRUPTED, rel, ps, path.read_bytes() if ps else None,
                                       f'size {st.st_size} differs from {e.size}', entry=e)
                    continue
                if deep:
                    if sha256_file(path) != e.sha:
                        self.classify_loss(report, CORRUPTED, rel, ps, path.read_bytes() if ps else None,
                                           'checksum differs from baseline', entry=e)
                        continue
                    done_bytes += e.size
                if par_state == 'ok':
                    report.add(HEALTHY, rel)
                if seen % 25 == 0:
                    self._tick(done_bytes, report.original_bytes, started, report, rel)
            for name in files:
                if name not in m.entries:
                    rel = f'{directory}/{name}' if directory else name
                    report.add(UNPROTECTED, rel, 'new image with no baseline')
        # Orphaned protection data
        for dirpath, _, names in os.walk(long_path(self.layout.data)):
            for n in names:
                if n.endswith('.par2') and n != DIRECTORY_MANIFEST + '.par2' and not n.startswith('master'):
                    rel_dir = Path(dirpath[len(long_path(self.layout.data)):].lstrip('\\/')).as_posix()
                    rel_dir = '' if rel_dir == '.' else rel_dir
                    original = (self.root / rel_dir / n[:-5]) if rel_dir else (self.root / n[:-5])
                    if not original.exists() and not (manifests.get(rel_dir) and n[:-5] in manifests[rel_dir][0].entries):
                        report.add(ORPHAN, f'{rel_dir}/{n}', 'recovery data for a file that is not in any manifest')
        return report

    def manifest_from_master(self, master, directory):
        """The directory manifest rebuilt from the archive-level manifest, if it reproduces the recorded checksum."""
        if not master or directory not in master.directories:
            return None
        candidate = mf.manifest_from_master(master, directory)
        return candidate if mf.sha256_of(mf.dumps(candidate)) == master.directories[directory][0] else None

    def agrees_with_master(self, m, directory, master):
        """Append-only rule: every fact in the master must appear unchanged in the directory manifest."""
        prefix = f'{directory}/' if directory else ''
        for rel, e in master.files.items():
            if rel.startswith(prefix) and '/' not in rel[len(prefix):]:
                mine = m.entries.get(e.name)
                if mine is None or mine.sha != e.sha or mine.size != e.size:
                    return False
        return True

    def check_masters(self, report, good, bad):
        for path, why in bad:
            report.add(PROTECTION_MISSING if why == 'missing' else PROTECTION_CORRUPTED,
                       path.relative_to(self.root).as_posix(), f'archive-level manifest {why}')
        if len(good) > 1:
            first = json.dumps(sorted(good[0][1].directories.items()))
            for path, m in good[1:]:
                if json.dumps(sorted(m.directories.items())) != first:
                    report.add(UNTRUSTED, path.relative_to(self.root).as_posix(),
                               'archive-level manifest copies differ (one is older)')

    def read_par2(self, path):
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return None, 'missing'
        except OSError:
            return None, 'damaged'
        ps = par2.parse(data)
        if not ps.complete:
            return None, 'damaged'
        return ps, ('ok' if ps.intact else 'damaged')

    def classify_loss(self, report, category, rel, ps, data, detail='', entry=None):
        """Corrupted or missing original: is there enough intact recovery data (or an identical copy) to rebuild it?"""
        state = par2.check(ps, data) if ps is not None else None
        report.add(category, rel, detail or (state.detail if state else 'no usable recovery data'))
        if state is not None and state.recoverable:
            report.add(RECOVERABLE, rel, f'{len(state.damaged_blocks)} damaged blocks, {state.recovery_blocks} recovery blocks')
        elif entry is not None and self.find_copy(entry):
            report.add(RECOVERABLE, rel, 'an identical copy exists elsewhere in the archive')
        elif state is None:
            report.add(UNRECOVERABLE, rel, 'recovery data unusable')
        else:
            report.add(UNRECOVERABLE, rel,
                       f'{len(state.damaged_blocks)} damaged blocks but only {state.recovery_blocks} recovery blocks')

    # =========================================================================================================
    # RECOVER
    # =========================================================================================================
    def plan_recovery(self):
        """Work out, without changing anything, what can be repaired. Returns a list of plan dicts."""
        plan = []
        manifests = self.load_all_manifests()
        master = self.consensus_master()
        groups = self.layout.by_directory()
        good, bad_masters = self.read_masters()
        if bad_masters and good:
            plan.append(dict(kind='rebuild-master', rel='archive-level manifests',
                             paths=[p for p, _ in bad_masters]))
        for directory in sorted(set(manifests) | (set(master.directories) if master else set()), key=str.lower):
            entry = manifests.get(directory)
            m = entry[0] if entry else None
            label = f'{directory}/{DIRECTORY_MANIFEST}' if directory else DIRECTORY_MANIFEST
            healthy = m is not None and m.trusted and (not master or self.agrees_with_master(m, directory, master))
            if not healthy:
                rebuilt = self.manifest_from_master(master, directory)
                if rebuilt is None:
                    plan.append(dict(kind='unrecoverable', rel=label, state='manifest', entry=None))
                    continue
                plan.append(dict(kind='rebuild-manifest', directory=directory, source='master', rel=label))
                m = rebuilt
            else:
                ps_m, state_m = self.read_par2(self.layout.manifest_path(directory).with_name(DIRECTORY_MANIFEST + '.par2'))
                if state_m != 'ok':
                    plan.append(dict(kind='rebuild-manifest-par2', directory=directory, rel=label + '.par2', manifest=m))
            for name, e in sorted(m.entries.items(), key=lambda kv: kv[0].lower()):
                rel = f'{directory}/{name}' if directory else name
                path = self.root / rel
                try:
                    st = path.stat()
                except OSError:
                    st = None
                ps, par_state = self.read_par2(self.layout.par2_path(rel))
                intact = st is not None and st.st_size == e.size and sha256_file(path) == e.sha
                if intact:
                    if par_state != 'ok':
                        plan.append(dict(kind='rebuild-par2', rel=rel, entry=e))
                    continue
                data = path.read_bytes() if st is not None else None
                if ps is not None and par2.check(ps, data).recoverable:
                    plan.append(dict(kind='restore', rel=rel, entry=e, source='par2', state='missing' if st is None else 'corrupted'))
                else:
                    copy = self.find_copy(e)
                    if copy:
                        plan.append(dict(kind='restore', rel=rel, entry=e, source=f'copy:{copy}', state='missing' if st is None else 'corrupted'))
                    else:
                        plan.append(dict(kind='unrecoverable', rel=rel, entry=e, state='missing' if st is None else 'corrupted'))
        return plan

    def find_copy(self, entry):
        """A byte-identical copy elsewhere in the archive (for example in Albums), verified by checksum."""
        albums = self.root / 'Albums'
        if not albums.is_dir():
            return None
        for dirpath, _, names in os.walk(long_path(albums)):
            for n in names:
                p = os.path.join(dirpath, n)
                try:
                    if os.stat(p).st_size == entry.size and sha256_file(p) == entry.sha:
                        return p
                except OSError:
                    continue
        return None

    def recover(self, confirm=None, dry_run=False):
        """Repair what can be repaired. `confirm(plan)` must return True before anything is changed."""
        with OperationLock(self.layout.lock_path, 'recover'):
            plan = self.plan_recovery()
            actions = [p for p in plan if p['kind'] != 'unrecoverable']
            result = dict(restored=[], rebuilt=[], failed=[], unrecoverable=[p['rel'] for p in plan if p['kind'] == 'unrecoverable'])
            if not actions or dry_run:
                result['plan'] = plan
                return result
            if confirm is not None and not confirm(plan):
                result['declined'] = True
                return result
            stamp = time.strftime('%Y%m%d-%H%M%S')
            staging = self.layout.quarantine / '_staging' / stamp
            for step in actions:
                self.check_cancel()
                try:
                    if step['kind'] == 'restore':
                        self._restore(step, staging, stamp)
                        result['restored'].append(step['rel'])
                    elif step['kind'] == 'rebuild-par2':
                        self._rebuild_par2(step)
                        result['rebuilt'].append(step['rel'])
                    elif step['kind'] == 'rebuild-manifest':
                        self._rebuild_manifest(step)
                        result['rebuilt'].append(step['rel'])
                    elif step['kind'] == 'rebuild-manifest-par2':
                        self.write_manifest(step['manifest'])
                        self._record(action='rebuild-manifest-par2', directory=step['directory'])
                        result['rebuilt'].append(step['rel'])
                    elif step['kind'] == 'rebuild-master':
                        self._rebuild_masters(step)
                        result['rebuilt'].append(step['rel'])
                except Exception as error:
                    result['failed'].append((step['rel'], f'{type(error).__name__}: {error}'))
                    self.log(f'RECOVERY FAILED {step["rel"]}: {error}')
            shutil.rmtree(long_path(staging.parent), ignore_errors=True) if not result['failed'] else None
            return result

    def _record(self, **fields):
        try:
            self.layout.logs.mkdir(parents=True, exist_ok=True)
            with open(long_path(self.layout.logs / 'recovery.jsonl'), 'a', encoding='utf8') as f:
                f.write(json.dumps(dict(when=now_london(), **fields)) + '\n')
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            pass

    def _restore(self, step, staging, stamp):
        rel, e = step['rel'], step['entry']
        target = self.root / rel
        damaged = None
        try:
            st = os.stat(long_path(target))
            damaged = target.read_bytes()
        except FileNotFoundError:
            st = None
        if step['source'] == 'par2':
            ps = par2.parse(self.layout.par2_path(rel).read_bytes())
            rebuilt = par2.repair(ps, damaged)
        else:
            rebuilt = Path(step['source'][5:]).read_bytes()
        import hashlib
        if hashlib.sha256(rebuilt).hexdigest() != e.sha or len(rebuilt) != e.size:
            raise ValueError('Reconstructed file does not match the trusted checksum; nothing was changed')
        stage_file = staging / rel
        atomic_write(stage_file, rebuilt)
        if sha256_file(stage_file) != e.sha:
            raise ValueError('Staged file failed verification; nothing was changed')
        # Commit: write beside the target, move the damaged original to quarantine, then rename into place.
        temp = target.parent / f'.guard-restore-{stamp}.tmp'
        os.makedirs(long_path(target.parent), exist_ok=True)
        with open(long_path(temp), 'wb') as f:
            f.write(rebuilt)
            f.flush()
            os.fsync(f.fileno())
        if sha256_file(temp) != e.sha:
            os.unlink(long_path(temp))
            raise OSError('Written copy failed read-back verification; nothing was changed')
        mtime = st.st_mtime_ns if st else e.mtime_ns
        os.utime(long_path(temp), ns=(mtime, mtime))
        kept = None
        try:
            if st is not None:
                # Keep a verified copy of the damaged original first, so that at no moment is the file absent.
                kept = self.layout.quarantine / stamp / rel
                atomic_write(kept, damaged)
            os.replace(long_path(temp), long_path(target))
        except BaseException:
            try:
                os.unlink(long_path(temp))
            except OSError:
                pass
            raise
        self._record(action='restore', file=rel, source=step['source'], quarantined=str(kept) if kept else None,
                     sha256=e.sha, state=step['state'])
        self.log(f'Recovered {rel} from {step["source"]}' + (f'; damaged original kept in {kept}' if kept else ''))

    def _rebuild_par2(self, step):
        rel, e = step['rel'], step['entry']
        cfg = self.layout.config
        result = worker.protect(str(self.root / rel), Path(rel).name, cfg.slice_size, cfg.redundancy,
                                cfg.min_recovery_blocks, cfg.max_file_mb * 1048576, e.sha)
        if 'par2' not in result:
            raise ValueError(result.get('error', 'original no longer matches its baseline'))
        atomic_write(self.layout.par2_path(rel), result['par2'])
        self._record(action='rebuild-par2', file=rel)
        self.log(f'Rebuilt recovery data for {rel}')

    def _rebuild_manifest(self, step):
        directory = step['directory']
        master = self.consensus_master()
        rebuilt = None
        if master and directory in master.directories:
            candidate = mf.manifest_from_master(master, directory)
            if mf.sha256_of(mf.dumps(candidate)) == master.directories[directory][0]:
                rebuilt = candidate
        if rebuilt is None:
            raise ValueError('No trusted archive-level manifest can rebuild this folder manifest')
        self.write_manifest(rebuilt)
        self._record(action='rebuild-manifest', directory=directory, source='master')
        self.log(f'Rebuilt manifest for {directory or "(top level)"} from the archive-level manifest')

    def _rebuild_masters(self, step):
        """Copy a trusted master over the damaged or missing copies."""
        master = self.consensus_master()
        source = next((p for p, m in self.read_masters()[0] if self.master_signature(m) == self.master_signature(master)), None)
        if source is None:
            raise ValueError('No trusted archive-level manifest to copy from')
        data = source.read_bytes()
        blob, _ = par2.build_bytes(data, 'master.manifest', 4096 if len(data) < 1_000_000 else 65536, 100, 2)
        for path in step['paths']:
            atomic_write(path, data)
            atomic_write(path.with_name(path.name + '.par2'), blob)
            self._record(action='rebuild-master', file=path.name)
        self.log('Rebuilt damaged archive-level manifest copies')
