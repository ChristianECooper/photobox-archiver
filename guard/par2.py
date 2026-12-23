"""Native PAR2 2.0 encoder, verifier and repairer for single-file recovery sets.

Follows the published PAR2 specification so the files interoperate with par2cmdline, MultiPar and others.
A recovery set here protects exactly one file and is stored in a single .par2 file holding the Main,
FileDesc and IFSC packets, the Creator packet, the recovery blocks, and a second copy of the three critical
packets at the end.

Limits (documented in ARCHITECTURE.md): repair is block-positional, so it handles damaged blocks,
truncation and loss, but does not search for data shifted by inserted or removed bytes.
"""
import hashlib, math, struct, zlib
from dataclasses import dataclass, field
from pathlib import Path
import numpy as np
from . import gf16

MAGIC = b'PAR2\x00PKT'
T_MAIN = b'PAR 2.0\x00Main\x00\x00\x00\x00'
T_FILE = b'PAR 2.0\x00FileDesc'
T_IFSC = b'PAR 2.0\x00IFSC\x00\x00\x00\x00'
T_RECV = b'PAR 2.0\x00RecvSlic'
T_CREATOR = b'PAR 2.0\x00Creator\x00'
HEADER = 64
CREATOR = b'Archive Guard (Photobox Archiver) native PAR2'

class Par2Error(Exception):
    pass

class RepairImpossible(Par2Error):
    pass

def md5(data):
    return hashlib.md5(data).digest()

def _pad4(data):
    return data + b'\x00' * (-len(data) % 4)

def packet(kind, body, set_id):
    body = _pad4(body)
    tail = set_id + kind + body
    return MAGIC + struct.pack('<Q', HEADER + len(body)) + md5(tail) + tail

# ---------------------------------------------------------------------------------------------------------
# Reading packets

@dataclass
class ParSet:
    set_id: bytes = b''
    slice_size: int = 0
    file_id: bytes = b''
    name: str = ''
    length: int = 0
    md5_full: bytes = b''
    md5_16k: bytes = b''
    block_hashes: list = field(default_factory=list)      # [(md5, crc32)]
    recovery: dict = field(default_factory=dict)          # exponent -> bytes
    good_packets: int = 0
    bad_packets: int = 0
    other_sets: int = 0
    unparsed: int = 0                                     # bytes that belong to no intact packet

    @property
    def blocks(self):
        return len(self.block_hashes)

    @property
    def intact(self):
        """Complete, with every byte of the file accounted for by intact packets."""
        return self.complete and not self.bad_packets and not self.unparsed

    @property
    def complete(self):
        """True when the packets needed to verify and repair are all present."""
        return bool(self.set_id and self.slice_size and self.file_id and self.block_hashes
                    and self.length and self.blocks == math.ceil(self.length / self.slice_size))

def _scan(data):
    """Yield (kind, set_id, body) for every intact packet; count damaged ones. Re-synchronises on the magic."""
    pos = 0
    bad = 0
    out = []
    covered = 0
    while True:
        pos = data.find(MAGIC, pos)
        if pos < 0:
            break
        header = data[pos:pos + HEADER]
        if len(header) < HEADER:
            bad += 1
            break
        (length,) = struct.unpack('<Q', header[8:16])
        if length < HEADER or length % 4 or pos + length > len(data):
            bad += 1
            pos += 1
            continue
        packet_bytes = data[pos:pos + length]
        if md5(packet_bytes[32:]) != packet_bytes[16:32]:
            bad += 1
            pos += 1
            continue
        out.append((packet_bytes[48:64], packet_bytes[32:48], packet_bytes[64:]))
        covered += length
        pos += length
    return out, bad, covered

def parse(data):
    """Parse a .par2 file's bytes. Damaged packets are counted and skipped, never trusted."""
    packets, bad, covered = _scan(data)
    ps = ParSet(bad_packets=bad, unparsed=len(data) - covered)
    mains = [(sid, body) for kind, sid, body in packets if kind == T_MAIN]
    for sid, body in mains:
        if md5(body) != sid or len(body) < 12:
            ps.bad_packets += 1
            continue
        slice_size, count = struct.unpack('<QI', body[:12])
        if count == 1 and len(body) >= 28:
            ps.set_id, ps.slice_size, ps.file_id = sid, slice_size, body[12:28]
            break
    if not ps.set_id:
        return ps
    seen = set()
    for kind, sid, body in packets:
        if sid != ps.set_id:
            ps.other_sets += 1
            continue
        if kind == T_FILE and len(body) >= 56 and body[:16] == ps.file_id and 'f' not in seen:
            ps.md5_full, ps.md5_16k = body[16:32], body[32:48]
            (ps.length,) = struct.unpack('<Q', body[48:56])
            ps.name = body[56:].rstrip(b'\x00').decode('utf8', 'replace')
            seen.add('f')
            ps.good_packets += 1
        elif kind == T_IFSC and body[:16] == ps.file_id and 'i' not in seen and (len(body) - 16) % 20 == 0:
            ps.block_hashes = [(body[16 + 20 * n:32 + 20 * n], struct.unpack('<I', body[32 + 20 * n:36 + 20 * n])[0])
                               for n in range((len(body) - 16) // 20)]
            seen.add('i')
            ps.good_packets += 1
        elif kind == T_RECV and len(body) == 4 + ps.slice_size:
            (exponent,) = struct.unpack('<I', body[:4])
            if exponent not in ps.recovery:
                ps.recovery[exponent] = body[4:]
                ps.good_packets += 1
        elif kind == T_MAIN:
            ps.good_packets += 1
    return ps

# ---------------------------------------------------------------------------------------------------------
# Encoding

def recovery_count(blocks, redundancy, minimum=1):
    """Recovery blocks for `blocks` source blocks at `redundancy` percent: rounded up, never below `minimum`."""
    return max(minimum, math.ceil(blocks * redundancy / 100))

def _block_words(raw, slice_size):
    if len(raw) < slice_size:
        raw = raw + b'\x00' * (slice_size - len(raw))
    return np.frombuffer(raw, dtype='<u2')

def build(path, slice_size=65536, redundancy=10, minimum=1, name=None):
    """Return (par2 bytes, info) protecting the file at `path`. Streams the file one block at a time."""
    path = Path(path)
    length = path.stat().st_size
    with path.open('rb') as f:
        return build_stream(f, length, name or path.name, slice_size, redundancy, minimum)

def build_bytes(data, name, slice_size=65536, redundancy=10, minimum=1):
    import io
    return build_stream(io.BytesIO(data), len(data), name, slice_size, redundancy, minimum)

def build_stream(f, length, name, slice_size=65536, redundancy=10, minimum=1):
    """Return (par2 bytes, info) for `length` bytes read from the binary file object `f`."""
    if slice_size % 4 or slice_size < 4:
        raise ValueError('Slice size must be a multiple of 4')
    if length == 0:
        raise Par2Error('Empty files cannot be protected')
    blocks = math.ceil(length / slice_size)
    count = recovery_count(blocks, redundancy, minimum)
    if blocks + count > 32768:
        raise Par2Error('Too many blocks; use a larger slice size')
    exponents = gf16.input_exponents(blocks)
    words = slice_size // 2
    acc = [np.zeros(words, dtype=np.uint16) for _ in range(count)]
    full, first = hashlib.md5(), hashlib.md5()
    hashes = []
    seen = 0
    if True:
        for i in range(blocks):
            raw = f.read(slice_size)
            seen += len(raw)
            full.update(raw)
            if i == 0:
                first.update(raw[:16384])
            padded = raw + b'\x00' * (slice_size - len(raw))
            hashes.append((md5(padded), zlib.crc32(padded) & 0xFFFFFFFF))
            lx = gf16.LOG[np.frombuffer(padded, dtype='<u2')]
            for e in range(count):
                acc[e] ^= gf16.mul_log(lx, (exponents[i] * e) % gf16.ORDER)
    if seen != length:
        raise Par2Error('File changed while it was being protected')
    file_name = name.encode('utf8')
    md5_16k = first.digest()
    file_id = md5(md5_16k + struct.pack('<Q', length) + file_name)
    main_body = struct.pack('<QI', slice_size, 1) + file_id
    set_id = md5(main_body)
    critical = [
        packet(T_MAIN, main_body, set_id),
        packet(T_FILE, file_id + full.digest() + md5_16k + struct.pack('<Q', length) + file_name, set_id),
        packet(T_IFSC, file_id + b''.join(h + struct.pack('<I', c) for h, c in hashes), set_id),
    ]
    out = bytearray()
    for p in critical:
        out += p
    out += packet(T_CREATOR, CREATOR, set_id)
    for e in range(count):
        out += packet(T_RECV, struct.pack('<I', e) + acc[e].astype('<u2').tobytes(), set_id)
    for p in critical:
        out += p
    info = dict(blocks=blocks, recovery_blocks=count, slice_size=slice_size,
                capacity_bytes=count * slice_size, percent=round(100 * count / blocks, 2),
                par2_bytes=len(out), length=length)
    return bytes(out), info

# ---------------------------------------------------------------------------------------------------------
# Verification

@dataclass
class Check:
    status: str                 # ok | damaged | missing | protection-damaged
    damaged_blocks: list = field(default_factory=list)
    size_ok: bool = True
    recovery_blocks: int = 0
    recoverable: bool = False
    detail: str = ''

def block_status(ps, data):
    """Indices of source blocks whose MD5 or CRC32 differ from the recovery set (positional comparison)."""
    bad = []
    for i, (want_md5, want_crc) in enumerate(ps.block_hashes):
        raw = data[i * ps.slice_size:(i + 1) * ps.slice_size]
        raw = raw + b'\x00' * (ps.slice_size - len(raw))
        if zlib.crc32(raw) & 0xFFFFFFFF != want_crc or md5(raw) != want_md5:
            bad.append(i)
    return bad

def check(ps, data):
    """Compare file bytes (or None if the file is missing) with a parsed recovery set."""
    if not ps.complete:
        return Check('protection-damaged', detail='Recovery data is incomplete or damaged')
    have = len(ps.recovery)
    if data is None:
        return Check('missing', list(range(ps.blocks)), False, have, have >= ps.blocks, 'File is missing')
    if len(data) == ps.length and md5(data) == ps.md5_full:
        return Check('ok', [], True, have, True)
    bad = block_status(ps, data)
    size_ok = len(data) == ps.length
    return Check('damaged', bad, size_ok, have, len(bad) <= have,
                 '' if size_ok else f'Size is {len(data)} bytes, expected {ps.length}')

# ---------------------------------------------------------------------------------------------------------
# Repair

def repair(ps, data):
    """Return the repaired file bytes, verified against the recorded MD5. Raises RepairImpossible if not possible.

    `data` is the damaged file's bytes, or None if the file is missing. Nothing is written here.
    """
    if not ps.complete:
        raise RepairImpossible('Recovery data is incomplete or damaged')
    data = data or b''
    state = check(ps, data if data else None)
    if state.status == 'ok':
        return data
    bad = sorted(state.damaged_blocks)
    if len(bad) > len(ps.recovery):
        raise RepairImpossible(f'{len(bad)} blocks are damaged but only {len(ps.recovery)} recovery blocks are intact')
    words = ps.slice_size // 2
    exps = gf16.input_exponents(ps.blocks)
    blocks = []
    for i in range(ps.blocks):
        raw = data[i * ps.slice_size:(i + 1) * ps.slice_size]
        blocks.append(None if i in bad else _block_words(raw, ps.slice_size))
    solved = {}
    if bad:
        chosen = sorted(ps.recovery)
        last_error = None
        for start in range(0, max(1, len(chosen) - len(bad) + 1)):
            use = chosen[start:start + len(bad)]
            if len(use) < len(bad):
                break
            rows = [[gf16.exp_of(exps[j] * e) for j in bad] for e in use]
            try:
                inverse = gf16.invert_matrix(rows)
            except ValueError as error:
                last_error = error
                continue
            known = []
            logs = {i: gf16.LOG[b] for i, b in enumerate(blocks) if b is not None}
            for e in use:
                acc = np.frombuffer(ps.recovery[e], dtype='<u2').copy()
                for i, lx in logs.items():
                    acc ^= gf16.mul_log(lx, (exps[i] * e) % gf16.ORDER)
                known.append(acc)
            for s, j in enumerate(bad):
                out = np.zeros(words, dtype=np.uint16)
                for r in range(len(use)):
                    c = inverse[s][r]
                    if c:
                        out ^= gf16.mul_log(gf16.LOG[known[r]], int(gf16.LOG[c]))
                solved[j] = out
            break
        else:
            raise RepairImpossible(f'Recovery matrix could not be inverted: {last_error}')
        if len(solved) != len(bad):
            raise RepairImpossible(f'Recovery matrix could not be inverted: {last_error}')
    result = bytearray()
    for i in range(ps.blocks):
        block = solved[i] if i in solved else blocks[i]
        result += block.astype('<u2').tobytes()
    result = bytes(result[:ps.length])
    if len(result) != ps.length or md5(result) != ps.md5_full:
        raise RepairImpossible('Repaired data does not match the recorded checksum; refusing to report success')
    return result

# ---------------------------------------------------------------------------------------------------------
# Convenience wrappers

def load(par2_path):
    return parse(Path(par2_path).read_bytes())

def glob_escape(text):
    return ''.join(f'[{c}]' if c in '*?[' else c for c in text)

def load_all(par2_path):
    """Parse a recovery set that may be spread across several files (index plus .volNNN+NN.par2 volumes)."""
    path = Path(par2_path)
    stem = path.name[:-5] if path.name.lower().endswith('.par2') else path.name
    base = stem.split('.vol')[0] if '.vol' in stem else stem
    blob = b''
    for f in sorted(path.parent.glob(glob_escape(base) + '*.par2')):
        try:
            blob += f.read_bytes()
        except OSError:
            pass
    return parse(blob)
