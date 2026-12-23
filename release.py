"""Build the Archive Guard release: an installation template and a zip of it, with checksums.

    python release.py            (needs vendor/python/python-embed.zip and vendor/wheels/*.whl)

The pinned inputs and their SHA-256 values live in release-inputs.json so the same release can be reproduced.
"""
import hashlib, json, shutil, subprocess, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from guard import __version__, install

def git(*args):
    try:
        return subprocess.run(['git', *args], cwd=HERE, capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return ''

def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def main():
    inputs = json.loads((HERE / 'release-inputs.json').read_text(encoding='utf8'))
    python_zip = HERE / 'vendor' / 'python' / 'python-embed.zip'
    wheels = HERE / 'vendor' / 'wheels'
    for name, want in inputs['files'].items():
        path = HERE / 'vendor' / name
        if sha256(path) != want:
            raise SystemExit(f'{name} does not match the pinned checksum')
    out = HERE / 'dist' / 'guard-release'
    shutil.rmtree(out, ignore_errors=True)
    commit = git('rev-parse', 'HEAD') + ('+modified' if git('status', '--porcelain', '--', 'guard') else '')
    template = install.build_installation(out / 'template', python_zip, wheels, HERE, dict(
        name='Archive Guard', version=__version__, commit=commit, repository=inputs.get('repository', '')))
    archive = out / f'archive-guard-{__version__}.zip'
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as z:
        for f in sorted(template.rglob('*')):
            if f.is_file():
                z.write(f, Path('template') / f.relative_to(template))
    (out / 'release.sha256').write_text(f'{sha256(archive)}  {archive.name}\n', encoding='utf8')
    print('Built', archive, round(archive.stat().st_size / 1e6), 'MB')
    print('Integrity manifest', install.read_manifest(template)[2])

if __name__ == '__main__':
    main()
