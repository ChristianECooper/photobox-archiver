import hashlib, threading, time
from io import BytesIO
from pathlib import Path
import pytest
from PIL import Image
import control, runner, verify
from archive import Archive, digest

def jpeg(n=0):
    f = BytesIO()
    Image.new('RGB', (10 + n, 20)).save(f, 'JPEG')
    return f.getvalue()

def test_verify_finds_missing_and_damaged(tmp_path):
    (tmp_path / 'Photos').mkdir()
    (tmp_path / '_metadata').mkdir()
    lines = []
    for name, data in (('a.jpg', b'one'), ('b.jpg', b'two'), ('c.jpg', b'three')):
        (tmp_path / 'Photos' / name).write_bytes(data)
        lines.append(f'{hashlib.sha256(data).hexdigest()}  Photos/{name}')
    (tmp_path / '_metadata' / 'manifest.sha256').write_text('\n'.join(lines), encoding='utf8')
    assert verify.verify(tmp_path) == (3, [], [])
    (tmp_path / 'Photos' / 'b.jpg').write_bytes(b'bad')
    (tmp_path / 'Photos' / 'c.jpg').unlink()
    assert verify.verify(tmp_path) == (3, ['Photos/c.jpg'], ['Photos/b.jpg'])
    with pytest.raises(FileNotFoundError):
        verify.verify(tmp_path / 'Photos')

def test_verify_recent_forgets_damaged_files(tmp_path):
    a = Archive(tmp_path / 'db', 2, 0, media=tmp_path / 'media')
    a.record('timeline', [('k1', 'a.jpg', 'Taken on 1 May 2020'), ('k2', 'b.jpg', 'Taken on 2 May 2020')])
    a.plan_layout()
    a.put('k1', jpeg(1), ['11x20px'])
    a.put('k2', jpeg(2), ['12x20px'])
    assert a.verify_recent(10) == (2, 0)
    a.path('k2').write_bytes(b'broken')
    assert a.verify_recent(10) == (2, 1)
    assert not a.path('k2').exists()
    assert [p.read_bytes() for p in (tmp_path / 'media' / '_quarantine').rglob('b.jpg')] == [b'broken']   # kept, not discarded
    assert a.one('SELECT 1 FROM files WHERE k=?', 'k2') is None and a.one('SELECT 1 FROM files WHERE k=?', 'k1')

def test_clean_temp_removes_part_files(tmp_path):
    a = Archive(tmp_path / 'db', 1, 0, media=tmp_path / 'media')
    folder = tmp_path / 'media' / 'Photos' / '2020'
    folder.mkdir(parents=True)
    (folder / 'x.part').write_bytes(b'')
    (folder / 'keep.jpg').write_bytes(b'x')
    assert a.clean_temp() == 1 and (folder / 'keep.jpg').exists()

def test_control_pause_and_stop():
    control.reset()
    control.set_paused(True)
    reached = []
    def worker():
        try:
            control.point()
            reached.append('ran')
            control.point()
        except control.Stopped:
            reached.append('stopped')
    t = threading.Thread(target=worker)
    t.start()
    time.sleep(0.6)
    assert reached == []
    control.set_paused(False)
    time.sleep(0.6)
    assert reached[:1] == ['ran']
    control.set_paused(True)
    t.join(5)
    control.reset()
    control.set_paused(True)
    t = threading.Thread(target=worker)
    reached.clear()
    t.start()
    control.request_stop()
    t.join(5)
    assert reached == ['stopped']
    control.reset()

def test_stopped_passes_through_exception_handlers():
    control.reset()
    control.request_stop()
    caught = []
    try:
        try:
            control.point()
        except Exception:
            caught.append('swallowed')
    except control.Stopped:
        caught.append('passed')
    assert caught == ['passed']
    control.reset()

def test_work_dir_is_stable_per_folder(tmp_path):
    assert runner.work_dir(tmp_path / 'a') == runner.work_dir(tmp_path / 'a')
    assert runner.work_dir(tmp_path / 'a') != runner.work_dir(tmp_path / 'b')

def test_probe_folder(tmp_path):
    runner.probe_folder(tmp_path / 'new' / 'deeper')
    assert not (tmp_path / 'new' / 'deeper' / '.photobox-probe').exists()
    (tmp_path / 'file').write_text('x')
    with pytest.raises(OSError):
        runner.probe_folder(tmp_path / 'file' / 'sub')

def test_friendly_messages():
    assert 'storage' in runner.friendly(RuntimeError('Periodic page reload to free browser storage'))
    assert 'signed you out' in runner.friendly(PermissionError('Session expired'))
    assert 'unexpected' in runner.friendly(KeyError('x')).lower()

def test_publish_database_copies_inventory(tmp_path):
    a = Archive(tmp_path / 'db', 1, 0, media=tmp_path / 'media')
    a.record('timeline', [('k', 'a.jpg', 'Taken on 1 May 2020')])
    runner.publish_database(a, tmp_path / 'media')
    copy = Archive(tmp_path / 'copy', 1, 0)
    copy.db.close()
    assert runner.scope_of(tmp_path / 'media' / '_metadata' / 'inventory.sqlite') == (1, 0)

def make_job(tmp_path, monkeypatch):
    job = runner.Job(runner.Settings(user='u', password='p', folder=str(tmp_path / 'media')))
    job.work = tmp_path / 'work'
    job.work.mkdir()
    job.page = object()
    return job

def test_download_recovers_from_drive_trouble_and_stalls(tmp_path, monkeypatch):
    import photobox
    job = make_job(tmp_path, monkeypatch)
    a = Archive(job.work, 3, 0, media=job.folder)
    a.record('timeline', [(f'k{i}', f'{i}.jpg', 'Taken on 1 May 2020') for i in range(3)])
    job.a = a
    monkeypatch.setattr(photobox, 'N', 3)
    monkeypatch.setattr(photobox, 'ready', lambda p: None)
    monkeypatch.setattr(control, 'sleep', lambda s: None)
    monkeypatch.setattr(job, 'ensure_signed_in', lambda: None)
    monkeypatch.setattr(job, 'wait_for_drive', lambda e: waits.append(str(e)))
    class Page:
        def goto(self, *a, **k): pass
        def wait_for_timeout(self, ms): pass
    job.page = Page()
    waits, calls = [], []
    def transfer(p, arch, limit, order):
        calls.append(order)
        n = len(calls)
        if n == 1:
            raise control.DriveError('disk gone')
        if n == 2:
            raise RuntimeError('Downloads stalled; reloading the page')
        if n == 3:
            arch.put('k0', jpeg(0), ['10x20px'])    # progress, but one photo short of the rest
            return 1, 2
        for i, k in enumerate(('k1', 'k2')):
            arch.put(k, jpeg(i + 1), [f'{11 + i}x20px'])
        return 2, 0
    monkeypatch.setattr(photobox, 'transfer', transfer)
    job.download()
    assert waits == ['disk gone']
    assert a.one('SELECT COUNT(*) FROM files')[0] == 3
    assert calls[3] != calls[2]      # the sort order alternates between passes

def test_layout_changes_stop_the_run(tmp_path, monkeypatch):
    import photobox
    job = make_job(tmp_path, monkeypatch)
    a = Archive(job.work, 2, 0, media=job.folder)
    a.record('timeline', [('k0', '0.jpg', ''), ('k1', '1.jpg', '')])
    job.a = a
    monkeypatch.setattr(photobox, 'N', 2)
    monkeypatch.setattr(photobox, 'ready', lambda p: (_ for _ in ()).throw(TimeoutError('Account totals')))
    monkeypatch.setattr(control, 'sleep', lambda s: None)
    monkeypatch.setattr(job, 'ensure_signed_in', lambda: None)
    class Page:
        def goto(self, *a, **k): pass
        def wait_for_timeout(self, ms): pass
    job.page = Page()
    with pytest.raises(runner.AppError, match='does not look'):
        job.download()

def test_window_builds_and_validates(tmp_path, monkeypatch):
    tk = pytest.importorskip('tkinter')
    import app
    monkeypatch.setattr(app, 'settings_path', lambda: tmp_path / 's.json')
    try:
        window = app.App()
    except tk.TclError:
        pytest.skip('no display')
    window.withdraw()
    window.start()
    assert 'email' in window.problem.cget('text')
    window.handle('account', dict(photos=100, albums=2, expiry='1 January 2030'))
    assert '1 January 2030' in window.expiry_label.cget('text')
    window.handle('download', dict(saved=50, total=100, name='x.jpg', skipped=1, session=50))
    assert '50 of 100' in window.count.cget('text')
    window.handle('failed', dict(text='boom'))
    assert 'boom' in window.result_text.cget('text')
    window.destroy()

def test_protect_option_and_progress_display(tmp_path, monkeypatch):
    tk = pytest.importorskip('tkinter')
    import app
    monkeypatch.setattr(app, 'settings_path', lambda: tmp_path / 's.json')
    try:
        window = app.App()
    except tk.TclError:
        pytest.skip('no display')
    window.withdraw()
    assert str(window.protect_albums_box.cget('state')) == 'disabled'
    window.protect.set(True)
    window.refresh_protect()
    assert str(window.protect_albums_box.cget('state')) == 'normal'
    window.handle('protect', dict(stage='Protecting images', bytes_done=2e9, bytes_total=8e9, rate=30e6, eta=600, current='a.jpg'))
    assert '2.0 of 8.0 GB' in window.count.cget('text') and '30 MB/s' in window.rate.cget('text')
    window.handle('protected', dict(folder='D:/x', protection=dict(clean=True, healthy=12, issues=0)))
    assert 'Protection complete' in window.result_title.cget('text') and '12' in window.result_text.cget('text')
    window.handle('done', dict(photos=5, distinct=5, albums=1, bytes=10, folder='D:/x',
                               protection=dict(clean=False, healthy=4, issues=1)))
    assert '1 items need attention' in window.result_text.cget('text')
    window.destroy()

def test_protect_job_emits_summary_and_reports_missing_package(tmp_path, monkeypatch):
    import guard.provision
    from guard import engine
    events = []
    monkeypatch.setattr(control, 'hook', lambda kind, **info: events.append((kind, info)))
    monkeypatch.setattr(runner, 'app_data', lambda: tmp_path / 'appdata')
    monkeypatch.setattr(runner, 'guard_template', lambda: None)
    runner.ProtectJob(tmp_path / 'archive').run()
    assert events[-1][0] == 'failed' and 'protection package' in events[-1][1]['text']
    report = engine.Report()
    report.add(engine.HEALTHY, 'a')
    monkeypatch.setattr(runner, 'guard_template', lambda: tmp_path)
    monkeypatch.setattr(guard.provision, 'provision', lambda *a, **k: dict(report=report))
    events.clear()
    runner.ProtectJob(tmp_path / 'archive', include_albums=True).run()
    kind, info = events[-1]
    assert kind == 'protected' and info['protection']['healthy'] == 1 and info['protection']['clean']

def test_download_refuses_while_archive_guard_is_working(tmp_path, monkeypatch):
    import socket, os, json
    monkeypatch.setattr(runner, 'app_data', lambda: tmp_path / 'appdata')
    folder = tmp_path / 'media'
    lock = folder / '_protection' / 'state' / 'operation.lock'
    lock.parent.mkdir(parents=True)
    lock.write_text(json.dumps(dict(pid=os.getpid(), host=socket.gethostname(), operation='encode', started='now')))
    job = runner.Job(runner.Settings(user='u', password='p', folder=str(folder)))
    with pytest.raises(runner.AppError, match='Archive Guard is working'):
        job.prepare()

def test_albums_option_has_an_info_tooltip_and_is_off_by_default(tmp_path, monkeypatch):
    tk = pytest.importorskip('tkinter')
    import app
    monkeypatch.setattr(app, 'settings_path', lambda: tmp_path / 's.json')
    try:
        window = app.App()
    except tk.TclError:
        pytest.skip('no display')
    window.withdraw()
    assert window.protect_albums.get() is False
    assert '\u24d8' in window.albums_info.cget('text')
    window.albums_tip.show()
    shown = [w for w in window.albums_tip.tip.winfo_children() if isinstance(w, tk.Label)]
    assert shown and 'hard link' in shown[0].cget('text') and 'exFAT' in shown[0].cget('text')
    window.albums_tip.hide()
    assert window.albums_tip.tip is None
    window.handle('live', dict(protected=1234, deferred=2, failed=None))
    assert '1,234 photos protected' in window.live.cget('text') and '2 left' in window.live.cget('text')
    window.destroy()

