"""Read-only inspection of where a file's data sits on the volume (Windows FSCTL_GET_RETRIEVAL_POINTERS).

It asks the filesystem for a file's extents as logical cluster numbers (LCNs). That says where the data is in the
volume's address space. It does NOT prove physical separation: the drive's own firmware may remap sectors, and a
USB bridge hides geometry. Nothing here writes to the volume or touches raw structures.
"""
import ctypes, os, struct
from pathlib import Path

FSCTL_GET_RETRIEVAL_POINTERS = 0x00090073
GENERIC_READ = 0x80000000
FILE_SHARE_ALL = 7
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
ERROR_MORE_DATA = 234
ERROR_HANDLE_EOF = 38

def extents(path):
    """Return [(first LCN, clusters)] for a file, or None if the file system cannot say."""
    if os.name != 'nt':
        return None
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = kernel.CreateFileW(str(Path(path).absolute()), GENERIC_READ, FILE_SHARE_ALL, None, OPEN_EXISTING,
                                FILE_ATTRIBUTE_NORMAL, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        return None
    try:
        found = []
        start = 0
        while True:
            inbuf = struct.pack('<q', start)
            outbuf = ctypes.create_string_buffer(64 * 1024)
            returned = ctypes.c_ulong(0)
            ok = kernel.DeviceIoControl(ctypes.c_void_p(handle), FSCTL_GET_RETRIEVAL_POINTERS, inbuf, len(inbuf),
                                        outbuf, len(outbuf), ctypes.byref(returned), None)
            error = ctypes.get_last_error()
            if not ok and error not in (ERROR_MORE_DATA,):
                return found if error == ERROR_HANDLE_EOF and found else (None if not found else found)
            count, _, starting_vcn = struct.unpack_from('<IIq', outbuf, 0)
            previous = starting_vcn
            for i in range(count):
                next_vcn, lcn = struct.unpack_from('<qq', outbuf, 16 + 16 * i)
                if lcn >= 0:
                    found.append((lcn, next_vcn - previous))
                previous = next_vcn
            if ok:
                return found
            start = previous
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))

def span(path):
    """(lowest LCN, highest LCN + 1) of a file's data, or None."""
    ext = extents(path)
    if not ext:
        return None
    return min(l for l, _ in ext), max(l + n for l, n in ext)

def describe(label_to_paths, cluster_bytes=131072):
    """Summarise where groups of files sit: {label: (first byte offset, last byte offset)} in GiB from volume start."""
    out = {}
    for label, paths in label_to_paths.items():
        lows, highs = [], []
        for p in paths:
            s = span(p)
            if s:
                lows.append(s[0])
                highs.append(s[1])
        if lows:
            out[label] = (min(lows) * cluster_bytes / 2**30, max(highs) * cluster_bytes / 2**30)
    return out
