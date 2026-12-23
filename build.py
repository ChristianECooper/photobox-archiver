"""Build the zipped app: python build.py  (run with an environment that has tkinter and pyinstaller)."""
import shutil, subprocess, sys, zipfile
from pathlib import Path

here = Path(__file__).resolve().parent
name = 'Photobox Archiver'
dist = here / 'dist'
subprocess.run([sys.executable, str(here / 'release.py')], check=True, cwd=here)   # builds dist/guard-release/template
shutil.rmtree(here / 'build', ignore_errors=True)
shutil.rmtree(dist / name, ignore_errors=True)
subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--windowed', '--onedir', '--name', name,
                '--collect-all', 'playwright', '--add-data', f'{dist / "guard-release" / "template"};guard-template',
                '--distpath', str(dist), '--workpath', str(here / 'build'),
                '--specpath', str(here / 'build'), str(here / 'app.py')], check=True, cwd=here)
folder = dist / name
shutil.copy(here / 'USER-GUIDE.txt', folder / 'READ ME FIRST.txt')
archive = dist / f'{name.replace(" ", "-")}.zip'
with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as z:
    for f in folder.rglob('*'):
        if f.is_file():
            z.write(f, Path(name) / f.relative_to(folder))
print('Built', archive, round(archive.stat().st_size / 1e6), 'MB')
