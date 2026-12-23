"""CPU-heavy work done in worker processes: read one image, hash it, decode it and build its recovery data."""
import hashlib, io, os, warnings
from . import par2
from .fsutil import long_path

def decodes(data):
    """True if the bytes decode completely as an image."""
    try:
        from PIL import Image
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            with Image.open(io.BytesIO(data)) as im:
                im.load()
        return True
    except Exception:
        return False

def protect(path, name, slice_size, redundancy, minimum, max_bytes, expect_sha=None):
    """Return a dict describing the file and its verified PAR2 bytes, or an `error` entry.

    With `expect_sha` the file must match it (used to rebuild missing recovery data from a verified original).
    """
    try:
        st = os.stat(long_path(path))
        if st.st_size == 0:
            return dict(name=name, error='Empty file')
        if st.st_size > max_bytes:
            return dict(name=name, error=f'Larger than the {max_bytes // 1048576} MB limit')
        with open(long_path(path), 'rb') as f:
            data = f.read()
        if len(data) != st.st_size:
            return dict(name=name, error='File changed while being read')
        sha = hashlib.sha256(data).hexdigest()
        if expect_sha and sha != expect_sha:
            return dict(name=name, size=len(data), sha=sha, mismatch=True)
        flag = 'ok' if decodes(data) else 'undecodable'
        blob, info = par2.build_bytes(data, name, slice_size, redundancy, minimum)
        state = par2.check(par2.parse(blob), data)          # protection must verify before it is written
        if state.status != 'ok':
            return dict(name=name, error='Generated recovery data failed its own verification')
        return dict(name=name, size=len(data), mtime_ns=st.st_mtime_ns, sha=sha, flag=flag, par2=blob, info=info)
    except OSError as error:
        return dict(name=name, error=f'I/O error: {error}', io=True)
    except Exception as error:
        return dict(name=name, error=f'{type(error).__name__}: {error}')
