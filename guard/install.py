"""Self-contained, relocatable installations of Archive Guard and the tools to verify and repair them.

An installation is a folder that runs from wherever it is, with no system Python, no internet and no administrator
rights:

    <install>\\
        python\\            Windows embeddable Python; python311._pth uses relative paths, so moving the folder
                          (or the drive getting a different letter) breaks nothing
        site-packages\\     the dependencies, unpacked from the wheels below
        wheels\\            the same dependencies as offline wheel files
        app\\guard\\        the application source
        run.bat           launcher
        INSTALL.json      version, git commit, repository URL, creation time
        integrity.manifest   SHA-256 of every file above (this file excepted)
        RECOVERY.txt

Embeddable Python has no virtual environments, so there is nothing to relocate or rebuild; if site-packages is
damaged it is unpacked again from the wheels, offline, after checking each wheel against the integrity manifest.

Trust model: an installation verifies itself with its own code, so a tampered installation could lie about itself.
The defence is redundancy: `repair-tools` compares all installations, trusts the integrity manifest that most of
them agree on, and the manifest's own checksum can be compared with the one published with the release.
"""
import hashlib, json, os, shutil, subprocess, sys, zipfile
from pathlib import Path
from .fsutil import atomic_write, now_london, long_path, sha256_file

MANIFEST_NAME = 'integrity.manifest'
HEADER = 'photobox-guard-install 1'
IGNORED_PARTS = {'__pycache__'}
LAUNCHER = ('@echo off\r\n'
            'setlocal\r\n'
            'set "INSTALL=%~dp0"\r\n'
            'set PYTHONDONTWRITEBYTECODE=1\r\n'
            'set PYTHONHOME=\r\n'
            'set PYTHONPATH=\r\n'
            '"%INSTALL%python\\python.exe" -X utf8 -B -m guard %*\r\n'
            'exit /b %errorlevel%\r\n')
RECOVERY_TEXT = '''ARCHIVE GUARD INSTALLATION

This folder is a complete, self-contained copy of the Archive Guard application.
Run run.bat from a command prompt, for example:   run.bat validate

To check this installation:      python\\python.exe -B -m guard.selfcheck .
If it reports damage, run repair-tools.bat in the archive folder: it rebuilds a damaged installation from a
healthy one after verifying every file. See the project documentation (RECOVERY.md) for rebuilding from the
GitHub release, which lists the checksum of the release package.

Note: an installation verifies itself with its own code. Compare integrity.manifest with the other installations
(repair-tools does this) or with the checksum published with the release if you suspect tampering.
'''

class InstallError(Exception):
    pass

def _files(install):
    install = Path(install)
    for p in sorted(install.rglob('*'), key=lambda p: p.as_posix().lower()):
        if p.is_file() and not (IGNORED_PARTS & set(p.relative_to(install).parts)) and p.name != MANIFEST_NAME:
            yield p

def build_manifest(install, identity):
    """Write integrity.manifest: identity lines, one `sha256 size path` line per file, and a self checksum."""
    install = Path(install)
    lines = [f'#{HEADER}'] + [f'#{k} {v}' for k, v in identity.items()]
    count = 0
    for p in _files(install):
        lines.append(f'{sha256_file(p)} {p.stat().st_size} {p.relative_to(install).as_posix()}')
        count += 1
    lines.append(f'#files {count}')
    body = ('\n'.join(lines) + '\n').encode('utf8')
    data = body + f'#manifest-sha256 {hashlib.sha256(body).hexdigest()}\n'.encode('utf8')
    atomic_write(install / MANIFEST_NAME, data)
    return hashlib.sha256(data).hexdigest()

def read_manifest(install):
    """(entries {path: (sha, size)}, identity {key: value}, sha256 of the manifest file) or raises InstallError."""
    path = Path(install) / MANIFEST_NAME
    try:
        data = path.read_bytes()
    except OSError as error:
        raise InstallError(f'Cannot read {MANIFEST_NAME}: {error}')
    text = data.decode('utf8', 'replace').split('\n')
    if text and text[-1] == '':
        text.pop()
    if not text or text[0] != f'#{HEADER}' or not text[-1].startswith('#manifest-sha256 '):
        raise InstallError('Integrity manifest is damaged')
    body_len = len('\n'.join(text[:-1]).encode('utf8')) + 1
    if hashlib.sha256(data[:body_len]).hexdigest() != text[-1][17:]:
        raise InstallError('Integrity manifest fails its own checksum')
    entries, identity = {}, {}
    for line in text[1:-1]:
        if line.startswith('#files '):
            continue
        if line.startswith('#'):
            k, _, v = line[1:].partition(' ')
            identity[k] = v
            continue
        sha, size, rel = line.split(' ', 2)
        entries[rel] = (sha, int(size))
    return entries, identity, hashlib.sha256(data).hexdigest()

def verify(install, deep=True):
    """List problems with an installation; an empty list means every file matches the integrity manifest."""
    install = Path(install)
    try:
        entries, identity, _ = read_manifest(install)
    except InstallError as error:
        return [str(error)]
    problems = []
    for rel, (sha, size) in entries.items():
        p = install / rel
        try:
            if p.stat().st_size != size:
                problems.append(f'{rel}: wrong size')
            elif deep and sha256_file(p) != sha:
                problems.append(f'{rel}: checksum differs')
        except OSError:
            problems.append(f'{rel}: missing')
    known = set(entries)
    for p in _files(install):
        if p.relative_to(install).as_posix() not in known:
            problems.append(f'{p.relative_to(install).as_posix()}: not in the manifest')
    return problems

def smoke_test(install):
    """Run the installation's own Python and import the application. Returns True if it starts."""
    python = Path(install) / 'python' / 'python.exe'
    try:
        done = subprocess.run([str(python), '-X', 'utf8', '-B', '-c',
                               'import guard, guard.engine, numpy, PIL, zoneinfo;'
                               'from guard.fsutil import now_london; print(now_london());'
                               'print(guard.__version__)'],
                              capture_output=True, text=True, timeout=120,
                              env={**os.environ, 'PYTHONHOME': '', 'PYTHONPATH': '', 'PYTHONDONTWRITEBYTECODE': '1'})
        return done.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False

# ---------------------------------------------------------------------------------------------------------
# Building an installation

KEEP_ZONES = ('Europe', 'UTC', 'GB', 'zones', 'Etc')

def prune_site_packages(site_packages):
    """Drop what the application never imports (tests, type stubs, C headers, f2py, unused time zones) so an
    installation has fewer, smaller files. Applied identically whenever site-packages is built or rebuilt."""
    site_packages = Path(site_packages)
    for path in list(site_packages.rglob('*')):
        if not path.exists():
            continue
        rel = path.relative_to(site_packages).parts
        if path.is_dir() and (path.name in ('tests', 'test') or rel[:3] == ('numpy', '_core', 'include')
                              or rel[:2] == ('numpy', 'f2py') or rel[:2] == ('numpy', '_pyinstaller')):
            shutil.rmtree(long_path(path), ignore_errors=True)
        elif path.is_file() and (path.suffix == '.pyi' or path.name == 'py.typed'):
            path.unlink()
    zones = site_packages / 'tzdata' / 'zoneinfo'
    if zones.is_dir():
        for entry in list(zones.iterdir()):
            if entry.name not in KEEP_ZONES and entry.name != '__init__.py' and entry.name != '__pycache__':
                shutil.rmtree(long_path(entry), ignore_errors=True) if entry.is_dir() else entry.unlink()

def unpack_wheels(wheels, site_packages):
    site_packages = Path(site_packages)
    shutil.rmtree(long_path(site_packages), ignore_errors=True)
    site_packages.mkdir(parents=True)
    for wheel in sorted(Path(wheels).glob('*.whl')):
        with zipfile.ZipFile(wheel) as z:
            z.extractall(site_packages)
    prune_site_packages(site_packages)

def build_installation(dest, python_zip, wheels, source_package, identity):
    """Create a complete installation at `dest`. `source_package` is the folder containing the `guard` package."""
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise InstallError(f'{dest} is not empty')
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(python_zip) as z:
        z.extractall(dest / 'python')
    pth = next((dest / 'python').glob('python*._pth'))
    stem = pth.name.split('.')[0]
    pth.write_text(f'{stem}.zip\n.\n..\\site-packages\n..\\app\n', encoding='ascii')
    shutil.copytree(wheels, dest / 'wheels', ignore=shutil.ignore_patterns('*.tmp'))
    unpack_wheels(dest / 'wheels', dest / 'site-packages')
    shutil.copytree(Path(source_package) / 'guard', dest / 'app' / 'guard',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    (dest / 'run.bat').write_bytes(LAUNCHER.encode('ascii'))
    (dest / 'RECOVERY.txt').write_text(RECOVERY_TEXT, encoding='utf8')
    info = dict(identity, created=now_london())
    (dest / 'INSTALL.json').write_text(json.dumps(info, indent=2), encoding='utf8')
    build_manifest(dest, {'version': identity.get('version', ''), 'commit': identity.get('commit', ''),
                          'repository': identity.get('repository', ''), 'created': info['created']})
    problems = verify(dest)
    if problems:
        raise InstallError('New installation failed verification: ' + '; '.join(problems[:3]))
    if not smoke_test(dest):
        raise InstallError('New installation does not start')
    return dest

def copy_installation(source, dest):
    """Copy an installation, checking every source file against the integrity manifest as it is read and every
    copy as it is read back. Nothing from an unverified source is ever left in place."""
    source, dest = Path(source), Path(dest)
    try:
        entries, _, _ = read_manifest(source)
    except InstallError as error:
        raise InstallError(f'Refusing to copy an unverified installation: {error}')
    extras = [p for p in _files(source) if p.relative_to(source).as_posix() not in entries]
    if extras:
        raise InstallError(f'Refusing to copy an unverified installation: {extras[0].name} is not in the manifest')
    staging = dest.with_name(dest.name + '.installing')
    shutil.rmtree(long_path(staging), ignore_errors=True)
    try:
        for rel in list(entries) + [MANIFEST_NAME]:
            with open(long_path(source / rel), 'rb') as f:
                data = f.read()
            if rel != MANIFEST_NAME:
                sha, size = entries[rel]
                if len(data) != size or hashlib.sha256(data).hexdigest() != sha:
                    raise InstallError(f'Refusing to copy an unverified installation: {rel} is damaged')
            target = staging / rel
            os.makedirs(long_path(target.parent), exist_ok=True)
            with open(long_path(target), 'wb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            with open(long_path(target), 'rb') as f:
                if hashlib.sha256(f.read()).digest() != hashlib.sha256(data).digest():
                    raise InstallError(f'{rel} changed while being copied')
    except BaseException:
        shutil.rmtree(long_path(staging), ignore_errors=True)
        raise
    shutil.rmtree(long_path(dest), ignore_errors=True)
    os.replace(long_path(staging), long_path(dest))
    return dest

# ---------------------------------------------------------------------------------------------------------
# Comparing and repairing installations

def survey(tools_dir, names=('Primary', 'Backup1', 'Backup2')):
    """{name: dict(exists, problems, manifest_sha)} for each installation."""
    result = {}
    for name in names:
        folder = Path(tools_dir) / name
        if not folder.is_dir():
            result[name] = dict(exists=False, problems=['not installed'], manifest_sha=None, path=folder)
            continue
        problems = verify(folder)
        try:
            manifest_sha = read_manifest(folder)[2]
        except InstallError:
            manifest_sha = None
        result[name] = dict(exists=True, problems=problems, manifest_sha=manifest_sha, path=folder)
    return result

def healthy_source(state):
    """The installation to copy from: verified, and sharing the manifest most installations agree on."""
    ok = {n: s for n, s in state.items() if s['exists'] and not s['problems']}
    if not ok:
        return None
    from collections import Counter
    votes = Counter(s['manifest_sha'] for s in ok.values())
    sha, _ = votes.most_common(1)[0]
    for name in ('Primary', 'Backup1', 'Backup2'):
        if name in ok and ok[name]['manifest_sha'] == sha:
            return name
    return None

def repair_installations(tools_dir, names=('Primary', 'Backup1', 'Backup2'), apply=True):
    """Rebuild every damaged or missing installation from a verified healthy one. Returns (state, actions)."""
    state = survey(tools_dir, names)
    source = healthy_source(state)
    actions = []
    if source is None:
        return state, [('none', 'No healthy installation exists. Rebuild from the release package (see RECOVERY.md).')]
    for name, s in state.items():
        if name == source or (s['exists'] and not s['problems'] and s['manifest_sha'] == state[source]['manifest_sha']):
            continue
        actions.append((name, f'rebuild from {source}'))
        if apply:
            damaged = s['path']
            if damaged.exists():
                _repair_in_place_or_replace(state[source]['path'], damaged)
            else:
                copy_installation(state[source]['path'], damaged)
            if verify(damaged):
                raise InstallError(f'{name} still fails verification after repair')
    return state, actions

def _repair_in_place_or_replace(source, damaged):
    """Fix a damaged installation by replacing it with a verified copy, keeping the old one until the new one passes."""
    aside = damaged.with_name(damaged.name + '.damaged')
    shutil.rmtree(long_path(aside), ignore_errors=True)
    os.replace(long_path(damaged), long_path(aside))
    try:
        copy_installation(source, damaged)
    except BaseException:
        shutil.rmtree(long_path(damaged), ignore_errors=True)
        os.replace(long_path(aside), long_path(damaged))
        raise
    shutil.rmtree(long_path(aside), ignore_errors=True)
