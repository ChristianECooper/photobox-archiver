import json, os, shutil, subprocess
from pathlib import Path
import numpy as np
import pytest
from PIL import Image
from guard import engine, install, provision
from guard.engine import Guard, Cancelled
from guard.layout import Config, Layout

HERE = Path(__file__).parent
VENDOR = HERE / 'vendor'
pytestmark = pytest.mark.skipif(os.name != 'nt' or not (VENDOR / 'python' / 'python-embed.zip').exists(),
                                reason='needs Windows and the vendored Python runtime and wheels')

def noisy(path, seed):
    rng = np.random.default_rng(seed)
    Image.fromarray(rng.integers(0, 255, (300, 400, 3), dtype=np.uint8)).save(path, 'JPEG', quality=95)

@pytest.fixture(scope='module')
def template(tmp_path_factory):
    out = tmp_path_factory.mktemp('release') / 'template'
    return install.build_installation(out, VENDOR / 'python' / 'python-embed.zip', VENDOR / 'wheels', HERE,
                                      dict(name='Archive Guard', version='test', commit='test', repository='none'))

@pytest.fixture
def archive(tmp_path):
    root = tmp_path / 'drive'
    for month in range(1, 5):
        folder = root / 'Photos' / '2021' / f'{month:02d} Month'
        folder.mkdir(parents=True)
        for n in range(3):
            noisy(folder / f'img{n}.jpg', month * 10 + n)
    return root

def run_bat(path, *args, env=None):
    return subprocess.run(['cmd', '/c', str(path), *args], capture_output=True, text=True, timeout=300,
                          env=env or os.environ)

def small_config():
    return Config(workers=1)

def test_installation_is_verified_and_starts(template):
    assert install.verify(template) == []
    assert install.smoke_test(template)
    pth = next((template / 'python').glob('python*._pth')).read_text()
    assert '..\\site-packages' in pth and '..\\app' in pth       # relative: relocatable

def test_staged_provisioning_installs_three_copies_apart(archive, template):
    result = provision.provision(archive, template, small_config())
    layout = Layout(archive)
    state = result['state']
    assert result['report'].clean and not result['partial']
    for name in provision.NAMES:
        assert not install.verify(layout.tools / name)
    assert state['Primary'] <= state['Backup1'] <= state['Backup2']
    total = sum(p.stat().st_size for p in layout.data.rglob('*.par2') if p.name != '_directory.manifest.par2')
    assert state['Primary_bytes_written'] == 0                              # installed before any data
    assert 0.3 * total < state['Backup1_bytes_written'] < 0.9 * total      # installed part-way through, by bytes
    assert set(provision.COMMANDS) <= {p.name for p in archive.iterdir()}
    assert 'allocation' in state

def test_interrupted_provisioning_resumes_without_creating_everything_together(archive, template):
    count = {'n': 0}
    def cancel():
        count['n'] += 1
        return count['n'] > 4
    with pytest.raises(Cancelled):
        provision.provision(archive, template, small_config(), cancel=cancel)
    layout = Layout(archive)
    state = provision.provision_state(layout)
    assert 'Primary' in state and 'Backup1' not in state and 'Backup2' not in state
    assert not (layout.tools / 'Backup1').exists()
    result = provision.provision(archive, template, small_config())
    state = result['state']
    assert result['report'].clean and 'Backup1' in state and 'Backup2' in state
    assert state['Backup1_bytes_written'] < sum(
        p.stat().st_size for p in layout.data.rglob('*.par2') if p.name != '_directory.manifest.par2')

def test_batch_files_fall_back_and_repair_tools_heals(archive, template):
    provision.provision(archive, template, small_config())
    layout = Layout(archive)
    ok = run_bat(archive / 'validate.bat')
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert 'healthy images' in ok.stdout
    victim = layout.tools / 'Primary' / 'site-packages' / 'tzdata' / '__init__.py'
    victim.write_bytes(victim.read_bytes() + b'# tampered\n')
    (layout.tools / 'Backup1' / 'app' / 'guard' / '__init__.py').write_bytes(b'broken')
    fallback = run_bat(archive / 'validate.bat')
    assert fallback.returncode == 0, fallback.stdout
    assert 'Primary failed its integrity check' in fallback.stdout and 'Backup1 failed' in fallback.stdout
    assert 'healthy images' in fallback.stdout
    fix = run_bat(archive / 'repair-tools.bat', '--yes')
    assert fix.returncode == 0, fix.stdout + fix.stderr
    assert all(not install.verify(layout.tools / n) for n in provision.NAMES)
    assert not run_bat(archive / 'validate.bat').stdout.count('failed its integrity check')

def test_each_installation_runs_without_the_root_batch_files(archive, template):
    provision.provision(archive, template, small_config())
    for name in provision.COMMANDS:
        (archive / name).unlink()
    for n in provision.NAMES:
        done = run_bat(archive / '_protection' / 'tools' / n / 'run.bat', 'validate')
        assert done.returncode == 0, done.stdout + done.stderr

def test_works_after_drive_letter_change_and_offline(archive, template, tmp_path):
    provision.provision(archive, template, small_config())
    letter = next(c for c in 'ZYXWVUTSR' if not Path(f'{c}:\\').exists())
    subprocess.run(['subst', f'{letter}:', str(archive)], check=True)
    try:
        bare = {'SystemRoot': os.environ['SystemRoot'], 'PATH': os.environ['SystemRoot'] + '\\System32',
                'TEMP': os.environ['TEMP'], 'HTTP_PROXY': 'http://127.0.0.1:9', 'HTTPS_PROXY': 'http://127.0.0.1:9'}
        done = run_bat(f'{letter}:\\validate.bat', env=bare)
        assert done.returncode == 0, done.stdout + done.stderr
        assert 'healthy images' in done.stdout
        # And the whole folder moved elsewhere
    finally:
        subprocess.run(['subst', f'{letter}:', '/d'])
    moved = tmp_path / 'elsewhere' / 'copy'
    shutil.copytree(archive, moved)
    done = run_bat(moved / 'validate.bat')
    assert done.returncode == 0, done.stdout + done.stderr

def test_recovery_through_the_batch_file(archive, template):
    provision.provision(archive, template, small_config())
    target = archive / 'Photos/2021/01 Month/img0.jpg'
    original = target.read_bytes()
    broken = bytearray(original)
    broken[3000] ^= 0xFF
    target.write_bytes(bytes(broken))
    assert run_bat(archive / 'validate.bat').returncode == 1
    done = run_bat(archive / 'recover.bat', '--yes')
    assert done.returncode == 0, done.stdout + done.stderr
    assert target.read_bytes() == original
    assert run_bat(archive / 'validate.bat').returncode == 0

def test_copying_refuses_an_unverified_installation(template, tmp_path):
    bad = tmp_path / 'bad'
    shutil.copytree(template, bad)
    victim = bad / 'app' / 'guard' / 'par2.py'
    victim.write_bytes(victim.read_bytes() + b'\n# evil\n')
    with pytest.raises(install.InstallError, match='unverified'):
        install.copy_installation(bad, tmp_path / 'target')
    assert not (tmp_path / 'target').exists()

def test_repair_when_no_installation_is_healthy(tmp_path, template):
    tools = tmp_path / 'tools'
    for n in provision.NAMES:
        shutil.copytree(template, tools / n)
        (tools / n / 'run.bat').write_bytes(b'x')
    state, actions = install.repair_installations(tools)
    assert actions and actions[0][0] == 'none'
