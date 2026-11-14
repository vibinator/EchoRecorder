"""CSymbol64 (engine name hash), implemented from the algorithm described at github.com/Dualgame/echo-symbols (CC0 data)."""
P = 0x95AC9329AC4BC9B5
M = (1 << 64) - 1


def _clmul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a <<= 1
        b >>= 1
    return r & M


TABLE = [_clmul(P, 2 * i) for i in range(256)]


def csymbol64(name):
    h = M
    for c in name.encode("ascii"):
        if 0x41 <= c <= 0x5A:
            c += 32
        h = ((h << 8) & M) ^ TABLE[h >> 56] ^ c
    return h
