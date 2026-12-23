import random, subprocess
from pathlib import Path
import numpy as np
import pytest
from guard import gf16, par2

PAR2_EXE = Path(__file__).parent / 'vendor' / 'par2' / 'par2.exe'
needs_reference = pytest.mark.skipif(not PAR2_EXE.exists(), reason='reference par2 not installed')

def sample(size, seed=1):
    return random.Random(seed).randbytes(size)

def protect(tmp_path, data, **kw):
    f = tmp_path / 'photo.jpg'
    f.write_bytes(data)
    blob, info = par2.build(f, **kw)
    (tmp_path / 'photo.jpg.par2').write_bytes(blob)
    return f, par2.parse(blob), info

def test_field_arithmetic():
    assert gf16.mul(2, 0x8000) == 0x100B          # x * x^15 reduces by the polynomial
    for a in (1, 2, 3, 12345, 65535):
        assert gf16.mul(a, gf16.inv(a)) == 1
    assert gf16.power(2, 16) == 0x100B
    assert gf16.input_exponents(4) == [1, 2, 4, 7]  # 3 and 5 share a factor with 65535
    v = np.arange(1, 1000, dtype=np.uint16)
    got = [int(x) for x in gf16.mul_log(gf16.LOG[v], int(gf16.LOG[777]))[:5]]
    assert got == [gf16.mul(int(x), 777) for x in v[:5]]
    assert list(gf16.mul_log(gf16.LOG[np.array([0], dtype=np.uint16)], 1234)) == [0]

def test_recovery_count_rounds_up():
    assert par2.recovery_count(41, 10) == 5
    assert par2.recovery_count(1, 10) == 1
    assert par2.recovery_count(3, 10) == 1
    assert par2.recovery_count(100, 10) == 10

def test_intact_file_verifies(tmp_path):
    data = sample(300_000)
    f, ps, info = protect(tmp_path, data)
    assert info['recovery_blocks'] == 1 and info['blocks'] == 5
    assert par2.check(ps, data).status == 'ok'

def test_single_bit_and_multi_block_repair(tmp_path):
    data = sample(700_000, 2)
    f, ps, info = protect(tmp_path, data, redundancy=30)
    assert info['recovery_blocks'] == 4
    broken = bytearray(data)
    broken[100_000] ^= 0x01
    state = par2.check(ps, bytes(broken))
    assert state.status == 'damaged' and state.damaged_blocks == [1] and state.recoverable
    assert par2.repair(ps, bytes(broken)) == data
    for offset in (5, 70_000, 400_000, 650_000):          # four separate blocks
        broken[offset:offset + 512] = b'\xAA' * 512
    assert par2.repair(ps, bytes(broken)) == data

def test_truncation_and_loss(tmp_path):
    data = sample(400_000, 3)
    f, ps, info = protect(tmp_path, data, redundancy=50)
    assert par2.repair(ps, data[:300_000]) == data
    with pytest.raises(par2.RepairImpossible):
        par2.repair(ps, data[:1])               # 7 blocks lost, only 4 recovery blocks
    ps_full = par2.parse(par2.build(f, redundancy=100)[0])
    assert par2.repair(ps_full, None) == data
    assert par2.check(ps_full, None).status == 'missing'

def test_trailing_garbage_is_removed(tmp_path):
    data = sample(100_000, 4)
    f, ps, info = protect(tmp_path, data)
    assert par2.repair(ps, data + b'junk') == data

def test_too_much_damage_is_refused(tmp_path):
    data = sample(700_000, 5)
    f, ps, info = protect(tmp_path, data, redundancy=10)       # 2 recovery blocks
    broken = bytearray(data)
    for offset in (0, 100_000, 200_000):
        broken[offset] ^= 0xFF
    assert not par2.check(ps, bytes(broken)).recoverable
    with pytest.raises(par2.RepairImpossible):
        par2.repair(ps, bytes(broken))

def test_corrupt_recovery_packets_reduce_capacity(tmp_path):
    data = sample(300_000, 6)
    f, ps, info = protect(tmp_path, data, redundancy=40)
    blob = (tmp_path / 'photo.jpg.par2').read_bytes()
    at = blob.find(par2.T_RECV)
    damaged = bytearray(blob)
    damaged[at + 40] ^= 0xFF                      # inside the first recovery block
    ps2 = par2.parse(bytes(damaged))
    assert len(ps2.recovery) == len(ps.recovery) - 1 and ps2.bad_packets >= 1
    broken = bytearray(data)
    broken[10] ^= 1
    assert par2.repair(ps2, bytes(broken)) == data

def test_index_survives_one_damaged_copy(tmp_path):
    data = sample(200_000, 7)
    f, ps, info = protect(tmp_path, data)
    blob = bytearray((tmp_path / 'photo.jpg.par2').read_bytes())
    blob[70] ^= 0xFF
    blob[200] ^= 0xFF
    assert par2.parse(bytes(blob)).complete        # the second copy at the end is used
    assert par2.parse(b'garbage' * 50).complete is False

def test_wrong_repair_is_never_reported_as_success(tmp_path):
    data = sample(300_000, 8)
    f, ps, info = protect(tmp_path, data, redundancy=40)
    ps.recovery[0] = bytes(len(ps.recovery[0]))   # poisoned recovery block that still has a valid packet
    broken = bytearray(data)
    broken[10] ^= 1
    with pytest.raises(par2.RepairImpossible):
        par2.repair(ps, bytes(broken))

def test_unicode_name_and_small_file(tmp_path):
    f = tmp_path / 'Fête – 写真.jpg'
    f.write_bytes(b'tiny photo bytes')
    blob, info = par2.build(f)
    ps = par2.parse(blob)
    assert ps.name == 'Fête – 写真.jpg' and info['blocks'] == 1 and info['recovery_blocks'] == 1
    assert par2.repair(ps, b'tiny photo bytez') == b'tiny photo bytes'

# ---- interoperability with par2cmdline-turbo, an independent implementation ------------------------------

def run_reference(*args, cwd):
    return subprocess.run([str(PAR2_EXE), *args], cwd=cwd, capture_output=True, text=True)

@needs_reference
def test_reference_verifies_and_repairs_our_file(tmp_path):
    data = sample(900_000, 9)
    f, ps, info = protect(tmp_path, data, redundancy=20)
    assert run_reference('verify', 'photo.jpg.par2', cwd=tmp_path).returncode == 0
    broken = bytearray(data)
    broken[300_000:300_800] = b'\x00' * 800
    f.write_bytes(bytes(broken))
    assert run_reference('verify', 'photo.jpg.par2', cwd=tmp_path).returncode != 0
    done = run_reference('repair', 'photo.jpg.par2', cwd=tmp_path)
    assert done.returncode == 0, done.stdout
    assert f.read_bytes() == data

@needs_reference
def test_reference_repairs_truncated_and_missing_from_our_file(tmp_path):
    data = sample(500_000, 10)
    f, ps, info = protect(tmp_path, data, redundancy=100)
    f.write_bytes(data[:200_000])
    assert run_reference('repair', 'photo.jpg.par2', cwd=tmp_path).returncode == 0
    assert f.read_bytes() == data
    f.unlink()
    assert run_reference('repair', 'photo.jpg.par2', cwd=tmp_path).returncode == 0
    assert f.read_bytes() == data

@needs_reference
def test_we_repair_with_reference_recovery_data(tmp_path):
    data = sample(900_000, 11)
    f = tmp_path / 'photo.jpg'
    f.write_bytes(data)
    made = run_reference('create', '-s65536', '-r20', '-n1', 'photo.jpg.par2', 'photo.jpg', cwd=tmp_path)
    assert made.returncode == 0, made.stdout
    ps = par2.load_all(tmp_path / 'photo.jpg.par2')
    assert ps.complete and len(ps.recovery) >= 3
    broken = bytearray(data)
    broken[100_000:101_000] = b'\xFF' * 1000
    broken[700_000] ^= 0x10
    assert par2.repair(ps, bytes(broken)) == data

@needs_reference
def test_we_recover_a_missing_file_from_reference_data(tmp_path):
    data = sample(150_000, 12)
    f = tmp_path / 'photo.jpg'
    f.write_bytes(data)
    assert run_reference('create', '-s65536', '-r100', '-n1', 'photo.jpg.par2', 'photo.jpg', cwd=tmp_path).returncode == 0
    ps = par2.load_all(tmp_path / 'photo.jpg.par2')
    assert par2.repair(ps, None) == data
