"""Staged provisioning: three installations created at different moments while protection data is written.

Order (the point is that the installations land in different parts of the volume, not all together):
  1. install and verify Primary
  2. generate protection data; when about half of it, measured in bytes written, is on disk: flush, install and
     verify Backup1
  3. generate the rest, flush
  4. install and verify Backup2
  5. validate the whole archive
Progress is saved after each step. A restart installs only what is missing, and Backup1 is installed as soon as
the half-way mark has been passed, so an interruption cannot make all three be created together at the end.
"""
import json
from pathlib import Path
from . import install, allocation
from .engine import Guard
from .fsutil import atomic_write, now_london, OperationLock
from .layout import Layout

NAMES = ('Primary', 'Backup1', 'Backup2')

BATCH = '''@echo off
rem Archive Guard launcher: uses the first installation that passes its integrity check.
setlocal EnableDelayedExpansion
set "ROOT=%~dp0"
set "TOOLS=%ROOT%_protection\\tools"
for %%I in (Primary Backup1 Backup2) do (
  if exist "!TOOLS!\\%%I\\python\\python.exe" (
    "!TOOLS!\\%%I\\python\\python.exe" -X utf8 -B -m guard.selfcheck "!TOOLS!\\%%I" >nul 2>&1
    if !errorlevel! equ 0 (
      call "!TOOLS!\\%%I\\run.bat" {command} --root "%ROOT%." %*
      exit /b !errorlevel!
    ) else (
      echo Installation %%I failed its integrity check; trying the next one.
    )
  )
)
echo No verified installation of Archive Guard was found.
echo Each folder under _protection\\tools has a RECOVERY.txt; see also the project's RECOVERY documentation.
exit /b 3
'''

COMMANDS = {'encode.bat': 'encode', 'validate.bat': 'validate', 'recover.bat': 'recover',
            'repair-tools.bat': 'repair-tools'}

def write_launchers(root):
    for name, command in COMMANDS.items():
        atomic_write(Path(root) / name, BATCH.format(command=command).replace('\n', '\r\n').encode('ascii'))

def provision_state(layout):
    try:
        return json.loads((layout.state / 'provision.json').read_text(encoding='utf8'))
    except (OSError, ValueError):
        return {}

def save_state(layout, state):
    state['updated'] = now_london()
    atomic_write(layout.state / 'provision.json', json.dumps(state, indent=1).encode('utf8'))

def allocation_report(layout, root):
    """Logical positions (GiB from the start of the volume) of each group of files. Read-only."""
    root = Path(root)
    groups = {}
    for name in NAMES:
        folder = layout.tools / name
        if folder.is_dir():
            groups[f'tools/{name}'] = [p for p in folder.rglob('*') if p.is_file() and 'python' not in p.parts][:400]
            groups[f'tools/{name} (python runtime)'] = [p for p in (folder / 'python').rglob('*') if p.is_file()][:50]
    groups['masters'] = [p for p in layout.archive.glob('master-*.manifest')]
    pars = []
    for p in layout.data.rglob('*.par2'):
        pars.append(p)
        if len(pars) >= 400:
            break
    groups['recovery data (sample)'] = pars
    images = [root / rel for rel, _ in layout.images()[:200]]
    groups['originals (sample)'] = images
    return allocation.describe(groups)

PAR2_NOTICE = """EMERGENCY PAR2 TOOL

par2.exe here is par2cmdline-turbo {version} (https://github.com/animetosho/par2cmdline-turbo), licensed GPL-2.0.
Its source code is available from that address. It is included only as an independent tool for repairing recovery
files without Archive Guard:

    par2 verify IMG_1234.jpg.par2
    par2 repair IMG_1234.jpg.par2

SHA-256 of par2.exe as tested: {sha}
"""

def install_emergency_par2(layout, exe, version='1.5.0'):
    """Copy a PAR2 command-line tool beside the installations, with its licence notice. Optional."""
    import hashlib, shutil
    exe = Path(exe)
    if not exe.is_file():
        return False
    target = layout.tools / 'par2'
    target.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(exe, target / 'par2.exe')
    sha = hashlib.sha256((target / 'par2.exe').read_bytes()).hexdigest()
    (target / 'README.txt').write_text(PAR2_NOTICE.format(version=version, sha=sha), encoding='utf8')
    return True

def install_tools(layout, guard, template, state, name, say=lambda text: None):
    """Install one tool copy (Primary, Backup1 or Backup2) unless a verified one is already there."""
    target = layout.tools / name
    if state.get(name) and not install.verify(target):
        return
    layout.tools.mkdir(parents=True, exist_ok=True)
    if target.exists():
        problems = install.verify(target)
        if not problems and install.smoke_test(target):
            state[name] = now_london()
            save_state(layout, state)
            return
    say(f'Installing {name}')
    install.copy_installation(template, target)
    if install.verify(target) or not install.smoke_test(target):
        raise install.InstallError(f'{name} failed validation after installation')
    state[name] = now_london()
    state[name + '_bytes_written'] = guard.protection_bytes_on_disk()
    save_state(layout, state)
    say(f'{name} installed and validated')

def provision(root, template, config=None, progress=None, cancel=None, log=None, limit=None, emergency_par2=None,
              deep_final=True):
    """Run or resume the staged provisioning. `template` is a verified installation folder to copy."""
    layout = Layout(root, config)
    say = log or (lambda text: None)
    guard = Guard(root, layout.config, progress=progress, cancel=cancel, log=log)
    layout.state.mkdir(parents=True, exist_ok=True)
    if not layout.config_path.exists():
        layout.save_config()
    state = provision_state(layout)

    def install_one(name):
        install_tools(layout, guard, template, state, name, say)

    install_one('Primary')
    write_launchers(root)
    if emergency_par2:
        install_emergency_par2(layout, emergency_par2)
    images = layout.images()
    total = sum(s for _, s in images)
    guard.anticipated_protection = guard.estimate_protection([s for _, s in images])[0]
    if not state.get('Backup1'):
        guard.milestones = [(0.5, lambda: install_one('Backup1'))]
    report = guard.encode(limit=limit)
    if limit:
        return dict(report=report, state=state, partial=True)
    install_one('Backup1')            # no-op if the half-way milestone already did it
    install_one('Backup2')
    final = guard.validate(deep=deep_final)
    state['validated'] = now_london()
    state['allocation'] = allocation_report(layout, root)
    save_state(layout, state)
    return dict(report=final, state=state, partial=False)
