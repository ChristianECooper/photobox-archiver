import hashlib, os, shutil
from pathlib import Path
import numpy as np
import pytest
from PIL import Image
from guard import engine, fsutil, manifest as mf, par2
from guard.engine import Guard, Cancelled
from guard.layout import Config, Layout

def noisy_image(path, seed, size=(400, 300), fmt='JPEG'):
    rng = np.random.default_rng(seed)
    Image.fromarray(rng.integers(0, 255, (size[1], size[0], 3), dtype=np.uint8)).save(path, fmt, quality=95)

@pytest.fixture
def archive(tmp_path):
    root = tmp_path / 'archive'
    for folder, names in {'Photos/2020/01 January': ['a.jpg', 'b.JPG'], 'Photos/2020/02 February': ['c.jpeg'],
                          'Photos/Unknown date': ['d.jpg', 'Fête – 写真.jpg']}.items():
        (root / folder).mkdir(parents=True)
        for n, name in enumerate(names):
            noisy_image(root / folder / name, hash((folder, name)) % 1000)
    noisy_image(root / 'Photos/2020/01 January/logo.png', 99, fmt='PNG')
    (root / 'Albums/Trip').mkdir(parents=True)
    shutil.copy(root / 'Photos/2020/01 January/a.jpg', root / 'Albums/Trip/a.jpg')
    (root / '_metadata').mkdir()
    (root / '_metadata/ignore.jpg').write_bytes(b'not protected')
    return root

def guard(root, **cfg):
    config = Config(workers=1, **cfg)
    return Guard(root, config)

def snapshot(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file() and '_protection' not in p.parts}

def protection_files(root):
    return {p.relative_to(root).as_posix(): p.stat().st_mtime_ns for p in (root / '_protection').rglob('*')
            if p.is_file() and 'logs' not in p.parts and 'state' not in p.parts}

def test_encode_protects_every_image_and_nothing_else(archive):
    before = snapshot(archive)
    g = guard(archive)
    report = g.encode()
    assert report.counts[engine.HEALTHY] == 6             # 5 jpg/jpeg plus the png; Albums and _metadata excluded
    assert snapshot(archive) == before                     # originals untouched
    layout = g.layout
    for rel in ('Photos/2020/01 January/a.jpg', 'Photos/Unknown date/Fête – 写真.jpg'):
        assert layout.par2_path(rel).exists()
    assert not layout.par2_path('Albums/Trip/a.jpg').exists()
    assert not any('ignore' in str(p) for p in (archive / '_protection').rglob('*'))
    m, status = g.read_manifest('Photos/2020/01 January')
    assert status == 'ok' and set(m.entries) == {'a.jpg', 'b.JPG', 'logo.png'}
    assert len(g.read_masters()[0]) == 3
    assert g.validate().clean

def test_albums_option_includes_copies(archive):
    g = guard(archive, include_albums=True)
    assert g.encode().counts[engine.HEALTHY] == 7

def test_repeat_run_changes_nothing(archive):
    g = guard(archive)
    g.encode()
    before = protection_files(archive)
    again = guard(archive).encode()
    assert protection_files(archive) == before
    assert again.counts[engine.HEALTHY] == 6 and not again.items

def test_incremental_addition(archive):
    guard(archive).encode()
    before = protection_files(archive)
    noisy_image(archive / 'Photos/2020/02 February/new.jpg', 5)
    report = guard(archive).encode()
    after = protection_files(archive)
    assert report.counts[engine.HEALTHY] == 7
    unchanged = {k: v for k, v in before.items() if '02 February' not in k and 'master' not in k}
    assert all(after[k] == v for k, v in unchanged.items())
    assert 'Photos/2020/02 February/new.jpg.par2' in {k.replace('_protection/data/', '') for k in after}
    assert guard(archive).validate().clean

def test_dry_run_writes_nothing(archive):
    report = guard(archive).encode(dry_run=True)
    assert report.counts[engine.UNPROTECTED] == 6
    assert not (archive / '_protection').exists()

def test_modified_image_is_never_rebaselined(archive):
    g = guard(archive)
    g.encode()
    target = archive / 'Photos/2020/01 January/a.jpg'
    data = bytearray(target.read_bytes())
    data[1000] ^= 0xFF
    target.write_bytes(bytes(data))
    manifest_before = g.layout.manifest_path('Photos/2020/01 January').read_bytes()
    par_before = g.layout.par2_path('Photos/2020/01 January/a.jpg').read_bytes()
    report = guard(archive).encode(deep=True)
    assert report.counts[engine.CORRUPTED] == 1
    assert g.layout.manifest_path('Photos/2020/01 January').read_bytes() == manifest_before
    assert g.layout.par2_path('Photos/2020/01 January/a.jpg').read_bytes() == par_before

def test_validate_reports_and_does_not_modify(archive):
    g = guard(archive)
    g.encode()
    target = archive / 'Photos/2020/01 January/a.jpg'
    data = bytearray(target.read_bytes())
    data[5000] ^= 0x01
    target.write_bytes(bytes(data))
    (archive / 'Photos/2020/02 February/c.jpeg').unlink()
    noisy_image(archive / 'Photos/2020/02 February/extra.jpg', 7)
    before = (snapshot(archive), protection_files(archive))
    report = g.validate()
    assert report.counts[engine.CORRUPTED] == 1 and report.counts[engine.MISSING] == 1
    assert report.counts[engine.RECOVERABLE] == 1 and report.counts[engine.UNRECOVERABLE] == 1   # a whole file needs 100%
    assert report.counts[engine.UNPROTECTED] == 1
    assert (snapshot(archive), protection_files(archive)) == before

def recover_all(g, confirm=lambda plan: True):
    return g.recover(confirm=confirm)

def test_recover_single_bit_flip_preserves_timestamps_and_quarantines(archive):
    g = guard(archive)
    g.encode()
    target = archive / 'Photos/2020/01 January/a.jpg'
    original = target.read_bytes()
    os.utime(target, (1_500_000_000, 1_500_000_000))
    data = bytearray(original)
    data[7000] ^= 0x04
    target.write_bytes(bytes(data))
    os.utime(target, (1_500_000_000, 1_500_000_000))
    result = recover_all(g)
    assert result['restored'] == ['Photos/2020/01 January/a.jpg'] and not result['failed']
    assert target.read_bytes() == original
    assert target.stat().st_mtime == 1_500_000_000
    kept = list((g.layout.quarantine).rglob('a.jpg'))
    assert len(kept) == 1 and kept[0].read_bytes() == bytes(data)
    assert (g.layout.logs / 'recovery.jsonl').exists()
    assert guard(archive).validate().clean

def test_recover_many_damage_shapes(archive):
    g = guard(archive, redundancy=100)
    g.encode()
    originals = {}
    jobs = {
        'Photos/2020/01 January/a.jpg': lambda b: b[:len(b) // 2],                       # truncated
        'Photos/2020/01 January/b.JPG': lambda b: b[:100] + bytes(4096) + b[4196:],      # sector-sized hole
        'Photos/2020/02 February/c.jpeg': None,                                          # deleted
        'Photos/Unknown date/Fête – 写真.jpg': lambda b: bytes(len(b[:9000])) and b[:3000] + b'\xAA' * 600 + b[3600:],
    }
    for rel, damage in jobs.items():
        p = archive / rel
        originals[rel] = p.read_bytes()
        if damage is None:
            p.unlink()
        else:
            p.write_bytes(damage(originals[rel]))
    declined = g.recover(confirm=lambda plan: False)
    assert declined.get('declined') and not (archive / 'Photos/2020/02 February/c.jpeg').exists()
    result = recover_all(g)
    assert not result['failed'] and len(result['restored']) == 4
    for rel, data in originals.items():
        assert (archive / rel).read_bytes() == data
    assert guard(archive).validate().clean

def test_unrecoverable_damage_is_refused_and_untouched(archive):
    g = guard(archive, redundancy=1)          # one recovery block per image
    g.encode()
    target = archive / 'Photos/2020/01 January/b.JPG'     # no album copy of this one
    data = bytearray(target.read_bytes())
    for offset in range(0, len(data), 70_000):
        data[offset] ^= 0xFF
    target.write_bytes(bytes(data))
    report = g.validate()
    assert report.counts[engine.UNRECOVERABLE] == 1
    result = recover_all(g)
    assert result['restored'] == [] and result['unrecoverable'] == ['Photos/2020/01 January/b.JPG']
    assert target.read_bytes() == bytes(data)

def test_album_copy_is_used_when_recovery_data_is_insufficient(archive):
    g = guard(archive, redundancy=1)
    g.encode()
    target = archive / 'Photos/2020/01 January/a.jpg'
    original = target.read_bytes()
    data = bytearray(original)
    for offset in range(0, len(data), 70_000):
        data[offset] ^= 0xFF
    target.write_bytes(bytes(data))
    result = recover_all(g)
    assert result['restored'] == ['Photos/2020/01 January/a.jpg']
    assert target.read_bytes() == original

def test_poisoned_recovery_data_never_reports_false_success(archive):
    g = guard(archive, redundancy=50)
    g.encode()
    rel = 'Photos/2020/02 February/c.jpeg'
    target = archive / rel
    original = target.read_bytes()
    par_path = g.layout.par2_path(rel)
    ps = par2.parse(par_path.read_bytes())
    blob = par_path.read_bytes()
    # Replace every recovery block with zeros but keep each packet's checksums valid.
    fake = bytearray()
    for exponent in sorted(ps.recovery):
        fake += par2.packet(par2.T_RECV, exponent.to_bytes(4, 'little') + bytes(ps.slice_size), ps.set_id)
    head = blob[:blob.find(par2.T_RECV) - 48]
    par_path.write_bytes(head + bytes(fake) + blob[blob.rfind(par2.MAGIC, 0, len(blob)) - 0:][:0])
    damaged = bytearray(original)
    damaged[100] ^= 0xFF
    target.write_bytes(bytes(damaged))
    result = recover_all(g)
    assert result['failed'] and not result['restored']
    assert target.read_bytes() == bytes(damaged)

def test_damaged_and_missing_protection_is_reported_then_rebuilt(archive):
    g = guard(archive)
    g.encode()
    rel_a, rel_b = 'Photos/2020/01 January/a.jpg', 'Photos/2020/01 January/b.JPG'
    blob = bytearray(g.layout.par2_path(rel_a).read_bytes())
    for i in range(0, len(blob), 3000):
        blob[i] ^= 0xFF
    g.layout.par2_path(rel_a).write_bytes(bytes(blob))
    g.layout.par2_path(rel_b).unlink()
    report = g.validate()
    assert report.counts[engine.PROTECTION_CORRUPTED] == 1 and report.counts[engine.PROTECTION_MISSING] == 1
    before = snapshot(archive)
    result = recover_all(g)
    assert sorted(result['rebuilt']) == sorted([rel_a, rel_b])
    assert snapshot(archive) == before and g.validate().clean

def test_damaged_and_missing_manifests_rebuild_from_masters(archive):
    g = guard(archive)
    g.encode()
    path_a = g.layout.manifest_path('Photos/2020/01 January')
    path_b = g.layout.manifest_path('Photos/2020/02 February')
    original_a, original_b = path_a.read_bytes(), path_b.read_bytes()
    path_a.write_bytes(original_a.replace(b'a.jpg', b'z.jpg'))
    path_b.unlink()
    report = g.validate()
    assert report.counts[engine.UNTRUSTED] >= 1 and report.counts[engine.PROTECTION_MISSING] >= 1
    assert not g.validate().clean
    result = recover_all(g)
    assert not result['failed']
    assert path_a.read_bytes() == original_a and path_b.read_bytes() == original_b
    assert g.validate().clean

def test_damaged_master_copies_are_detected_and_rebuilt(archive):
    g = guard(archive)
    g.encode()
    first, second = g.master_paths()[:2]
    original = first.read_bytes()
    first.write_bytes(original[:-30])
    second.unlink()
    assert g.validate().counts[engine.PROTECTION_CORRUPTED] + g.validate().counts[engine.PROTECTION_MISSING] >= 2
    result = recover_all(g)
    assert first.read_bytes() == original and second.read_bytes() == original
    assert g.validate().clean

def test_interrupted_encode_resumes(archive):
    stop = {'after': 3, 'n': 0}
    def cancel():
        stop['n'] += 1
        return stop['n'] > stop['after']
    g = Guard(archive, Config(workers=1), cancel=cancel)
    with pytest.raises(Cancelled):
        g.encode()
    leftovers = archive / '_protection/data/Photos/stray' / '.guard-abc123.tmp'
    leftovers.parent.mkdir(parents=True)
    leftovers.write_bytes(b'half written')
    report = guard(archive).encode()
    assert not leftovers.exists()
    assert report.counts[engine.HEALTHY] == 6
    assert guard(archive).validate().clean

def test_concurrent_operations_are_refused(archive):
    g = guard(archive)
    g.layout.state.mkdir(parents=True)
    with fsutil.OperationLock(g.layout.lock_path, 'recover'):
        with pytest.raises(fsutil.Busy):
            g.encode()
    guard(archive).encode()                       # lock released, works again

def test_stale_lock_from_dead_process_is_taken_over(archive):
    g = guard(archive)
    g.layout.state.mkdir(parents=True)
    g.layout.lock_path.write_text('{"pid": 99999999, "host": "%s", "operation": "encode"}' % __import__('socket').gethostname())
    assert g.encode().counts[engine.HEALTHY] == 6

def test_insufficient_space_stops_before_writing(archive, monkeypatch):
    monkeypatch.setattr(engine, 'free_bytes', lambda p: 1000)
    with pytest.raises(OSError, match='Not enough free space'):
        guard(archive).encode()
    assert not any((archive / '_protection/data').rglob('*.par2')) if (archive / '_protection/data').exists() else True

def test_long_paths(tmp_path):
    root = tmp_path / 'archive'
    deep = root / 'Photos' / ('x' * 100) / ('y' * 100) / ('z' * 60)
    os.makedirs(fsutil.long_path(deep))
    noisy_image(fsutil.long_path(deep / ('n' * 40 + '.jpg')), 1)
    g = guard(root)
    assert g.encode().counts[engine.HEALTHY] == 1
    assert g.validate().clean

def test_pre_existing_corruption_is_distinguished(archive):
    (archive / 'Photos/2020/01 January/broken.jpg').write_bytes(open(archive / 'Photos/2020/01 January/a.jpg', 'rb').read()[:3000])
    g = guard(archive)
    report = g.encode()
    assert report.counts[engine.PRE_EXISTING] == 1
    again = g.validate()
    assert again.counts[engine.PRE_EXISTING] == 1 and again.counts[engine.CORRUPTED] == 0

def test_manifest_format_round_trip_and_tamper_detection():
    m = mf.Manifest('Photos/x y', 'now')
    m.add(mf.Entry('a b.jpg', 10, 5, 'ok', 'a' * 64))
    m.add(mf.Entry('é.jpg', 11, 6, 'undecodable', 'b' * 64))
    data = mf.dumps(m)
    back = mf.loads(data)
    assert back.trusted and back.entries == m.entries and back.directory == 'Photos/x y'
    assert not mf.loads(data.replace(b'a b.jpg', b'a c.jpg')).trusted
    assert not mf.loads(data[:-10]).trusted
    with pytest.raises(mf.BaselineConflict):
        m.add(mf.Entry('a b.jpg', 10, 5, 'ok', 'c' * 64))
    assert m.add(mf.Entry('a b.jpg', 10, 5, 'ok', 'a' * 64)) is False

def test_london_timestamp_format():
    import re
    assert re.fullmatch(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d (GMT|BST)', fsutil.now_london())

def test_interrupted_recovery_leaves_the_file_recoverable(archive, monkeypatch):
    g = guard(archive)
    g.encode()
    target = archive / 'Photos/2020/01 January/b.JPG'
    original = target.read_bytes()
    broken = bytearray(original)
    broken[2000] ^= 0xFF
    target.write_bytes(bytes(broken))
    real = os.replace
    def failing(src, dst, *a, **k):
        if os.path.normcase(os.fspath(dst)).endswith(os.path.normcase('01 January\\b.JPG')):
            raise OSError('simulated power loss')
        return real(src, dst, *a, **k)
    monkeypatch.setattr(os, 'replace', failing)
    result = recover_all(g)
    assert result['failed'] and target.read_bytes() == bytes(broken)       # untouched, never missing
    monkeypatch.setattr(os, 'replace', real)
    again = recover_all(g)
    assert again['restored'] == ['Photos/2020/01 January/b.JPG'] and target.read_bytes() == original
    assert not list(target.parent.glob('.guard-*'))
    assert guard(archive).validate().clean

def test_transient_write_errors_are_retried_then_reported(archive, monkeypatch):
    g = guard(archive)
    calls = {'n': 0}
    def flaky():
        calls['n'] += 1
        if calls['n'] < 3:
            raise OSError('the device is not ready')
        return 'written'
    assert g.retrying(flaky, 'x', waits=(0.01, 0.01, 0.01)) == 'written' and calls['n'] == 3
    def always():
        raise OSError('gone')
    with pytest.raises(OSError, match='gone'):
        g.retrying(always, 'x', waits=(0.01, 0.01))
