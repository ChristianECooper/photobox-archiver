"""Arithmetic in GF(2^16) as used by PAR2: generator 2, polynomial x^16 + x^12 + x^3 + x + 1 (0x1100B).

Vectors are numpy uint16 arrays holding little-endian 16-bit words. Multiplication by a constant uses
log/antilog tables. Zero maps to a sentinel log whose antilog entries are zero, so no masking is needed.
"""
import math
import numpy as np

POLY = 0x1100B
ORDER = 65535
_SENTINEL = 2 * ORDER

def _tables():
    exp = np.zeros(3 * ORDER, dtype=np.uint16)
    log = np.zeros(65536, dtype=np.uint32)
    x = 1
    for i in range(ORDER):
        exp[i] = x
        exp[i + ORDER] = x
        log[x] = i
        x <<= 1
        if x & 0x10000:
            x ^= POLY
    log[0] = _SENTINEL
    return exp, log

EXP, LOG = _tables()

def mul(a, b):
    if a == 0 or b == 0:
        return 0
    return int(EXP[int(LOG[a]) + int(LOG[b])])

def inv(a):
    if a == 0:
        raise ZeroDivisionError('zero has no inverse in GF(2^16)')
    return int(EXP[ORDER - int(LOG[a])])

def power(a, e):
    if e == 0:
        return 1
    if a == 0:
        return 0
    return int(EXP[(int(LOG[a]) * e) % ORDER])

def exp_of(n):
    """2 raised to n."""
    return int(EXP[n % ORDER])

def input_exponents(count):
    """Logarithms n (base 2) of the PAR2 input block constants: the first `count` n with gcd(n, 65535) == 1."""
    found = []
    n = 0
    while len(found) < count:
        n += 1
        if n >= ORDER:
            raise ValueError('Too many input blocks')
        if math.gcd(n, ORDER) == 1:
            found.append(n)
    return found

def mul_log(vec_log, log_c):
    """Multiply a vector, given as LOG[vec], by the constant whose log is log_c."""
    return EXP[vec_log + log_c]

def invert_matrix(rows):
    """Invert a square matrix of ints in GF(2^16) by Gauss-Jordan elimination. Raises ValueError if singular."""
    n = len(rows)
    a = [list(r) + [1 if i == j else 0 for j in range(n)] for i, r in enumerate(rows)]
    for col in range(n):
        pivot = next((r for r in range(col, n) if a[r][col]), None)
        if pivot is None:
            raise ValueError('Singular recovery matrix')
        a[col], a[pivot] = a[pivot], a[col]
        scale = inv(a[col][col])
        a[col] = [mul(v, scale) for v in a[col]]
        for r in range(n):
            if r != col and a[r][col]:
                f = a[r][col]
                a[r] = [v ^ mul(f, w) for v, w in zip(a[r], a[col])]
    return [row[n:] for row in a]
