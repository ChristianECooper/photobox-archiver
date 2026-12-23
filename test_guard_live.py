import os
from pathlib import Path
import pytest
from guard import engine, worker, provision as prov
from guard.engine import Guard
from guard.layout import Config
from guard.live import LiveProtector
from test_guard_engine import noisy_image, recover_all, snapshot

FOLDER = 'Photos/2020/01 January'

@pytest.fixture
def root(tmp_path):
    root = tmp_path / 'archive'
    (root / FOLDER).mkdir(parents=True)
    (root / 'Photos/Unknown date').mkdir(parents=True)
    for n in range(8):
        noisy_image(root / FOLDER / f'p{n}.jpg', n)
    noisy_image(root / 'Photos/Unknown date/Fête.jpg', 50)
    return root

def rels(root):
    return sorted(p.relative_to(root).as_posix() for p in (root / 'Photos').rglob('*.jpg'))

def live(root, **kw):
    kw.setdefault('install_tools', False)
    return LiveProtector(root, None, Config(workers=1), **kw)

def test_photos_are_protected_as_they_arrive_and_the_result_is_a_normal_archive(root):
    before = snapshot(root)
    lp = live(root, lag=3).start()
    for rel in rels(root):
        lp.submit(rel)
    assert len(lp.pending) == 3                      # the newest photos are held back until more have arrived
    summary = lp.close()
    assert summary == dict(protected=9, deferred=0, failed=None)
    assert snapshot(root) == before                  # originals untouched
    g = Guard(root, Config(workers=1))
    report = g.encode()                              # nothing left to do, and nothing is rewritten
    assert report.counts[engine.HEALTHY] == 9 and not report.counts[engine.UNPROTECTED]
    assert g.validate(deep=True).clean
    assert len(g.read_masters()[0]) == 3
    assert not (g.layout.lock_path).exists()         # the lock is released

def test_live_protection_repairs_like_batch_protection(root):
    lp = live(root, lag=0).start()
    for rel in rels(root):
        lp.submit(rel)
    lp.close()
    target = root / FOLDER / 'p3.jpg'
    original = target.read_bytes()
    damaged = bytearray(original)
    damaged[6000] ^= 0x10
    target.write_bytes(bytes(damaged))
    g = Guard(root, Config(workers=1))
    assert not g.validate().clean
    result = recover_all(g)
    assert result['restored'] == [f'{FOLDER}/p3.jpg'] and not result['failed']
    assert target.read_bytes() == original

def test_a_failure_never_reaches_the_downloader_and_the_final_pass_catches_up(root, monkeypatch):
    real = worker.protect
    monkeypatch.setattr(worker, 'protect', lambda *a, **k: dict(name=a[1], error='I/O error: simulated', io=True))
    lp = live(root, lag=0).start()
    for rel in rels(root):
        lp.submit(rel)                               # must not raise
    summary = lp.close()
    assert summary['protected'] == 0 and summary['deferred'] == 9
    monkeypatch.setattr(worker, 'protect', real)
    report = Guard(root, Config(workers=1)).encode()
    assert report.counts[engine.HEALTHY] == 9 and Guard(root, Config(workers=1)).validate().clean

def test_an_unexpected_error_is_contained(root, monkeypatch):
    monkeypatch.setattr(Guard, 'protect_new', lambda self, *a: (_ for _ in ()).throw(RuntimeError('boom')))
    lp = live(root, lag=0).start()
    lp.submit(rels(root)[0])
    summary = lp.close()
    assert summary['deferred'] == 1 and 'boom' in summary['failed']

def test_tools_are_installed_at_the_start_and_at_half_way(root, monkeypatch):
    installed = []
    monkeypatch.setattr(prov, 'install_tools', lambda layout, guard, template, state, name, say=None:
                        (installed.append(name), state.__setitem__(name, 'now')))
    lp = LiveProtector(root, None, Config(workers=1), total=8, lag=0).start()
    assert installed == ['Primary']
    for rel in rels(root)[:3]:
        lp.submit(rel)
    lp.close()
    assert installed == ['Primary']                  # fewer than half protected
    installed.clear()
    lp = LiveProtector(root, None, Config(workers=1), total=9, lag=0).start()
    for rel in rels(root):
        lp.submit(rel)
    lp.close()
    assert installed.count('Backup1') == 1 and 'Backup2' not in installed      # Backup2 is left to the final pass

def test_a_second_operation_is_refused_while_live_protection_runs(root):
    lp = live(root).start()
    with pytest.raises(Exception, match='already running'):
        Guard(root, Config(workers=1)).encode()
    lp.close()
    assert Guard(root, Config(workers=1)).encode().counts[engine.HEALTHY] == 9

def test_stopping_defers_instead_of_failing(root):
    stop = []
    lp = LiveProtector(root, None, Config(workers=1), lag=0, install_tools=False, cancel=lambda: bool(stop)).start()
    stop.append(1)
    for rel in rels(root):
        lp.submit(rel)
    summary = lp.close()
    assert summary['protected'] == 0 and summary['failed'] is None
    assert Guard(root, Config(workers=1)).encode().counts[engine.HEALTHY] == 9

def test_archive_reports_saved_photos_and_survives_a_bad_listener(tmp_path):
    from io import BytesIO
    from PIL import Image
    from archive import Archive
    f = BytesIO()
    Image.new('RGB', (10, 20)).save(f, 'JPEG')
    a = Archive(tmp_path / 'db', 2, 0, media=tmp_path / 'media')
    a.record('timeline', [('k1', 'a.jpg', 'Taken on 1 May 2020'), ('k2', 'b.jpg', 'Taken on 2 May 2020')])
    a.plan_layout()
    seen = []
    a.on_saved = seen.append
    a.put('k1', f.getvalue(), ['10x20px'])
    assert seen == [a.path('k1').relative_to(tmp_path / 'media').as_posix()] and seen[0].startswith('Photos/')
    a.on_saved = lambda rel: 1 / 0
    a.put('k2', f.getvalue(), ['10x20px'])           # the failing listener must not fail the save
    assert a.one('SELECT COUNT(*) FROM files')[0] == 2

def test_job_wires_live_protection_into_the_download_and_releases_it(tmp_path, monkeypatch):
    import runner
    from archive import Archive
    monkeypatch.setattr(runner, 'app_data', lambda: tmp_path / 'appdata')
    monkeypatch.setattr(runner, 'guard_template', lambda: tmp_path)
    monkeypatch.setattr(prov, 'install_tools', lambda layout, guard, template, state, name, say=None: None)
    folder = tmp_path / 'media'
    job = runner.Job(runner.Settings(user='u', password='p', folder=str(folder), protect=True))
    job.a = Archive(tmp_path / 'db', 1, 0, media=folder)
    job.start_protection(3)
    assert job.a.on_saved is not None and job.live is not None
    assert (folder / '_protection/state/operation.lock').exists()
    summary = job.stop_protection()
    assert summary == dict(protected=0, deferred=0, failed=None)
    assert job.live is None and job.a.on_saved is None
    assert not (folder / '_protection/state/operation.lock').exists()

def test_job_without_protection_does_nothing(tmp_path):
    import runner
    job = runner.Job(runner.Settings(user='u', password='p', folder=str(tmp_path / 'media'), protect=False))
    job.start_protection(3)
    assert job.live is None and job.stop_protection() is None
