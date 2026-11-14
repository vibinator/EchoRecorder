"""The game's 64-bit name hash (CSymbol64), reimplemented from echovr.exe 34.4.631547.1:
FUN_140107f80 (name -> hash), FUN_140107fd0 (mix with table), FUN_1401080b0 (8-way byte shuffle)."""
M = (1 << 64) - 1
_t = [l.strip() for l in open(__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "tables.txt")) if not l.startswith("#") and l.strip()]
T1 = [int(x, 16) for x in _t[:256]]   # 0x1416cf920
T2 = [int(x, 16) for x in _t[256:512]]  # 0x1416d0120


def _shuf(p1, p2, p3, p4, p5, p6, p7, p8):
    p4 = (p4 >> 32 ^ p4) & M; p5 = (p5 << 32 ^ p5) & M; p3 = (p3 >> 32 ^ p3) & M; p8 = (p8 << 32 ^ p8) & M
    p2 = (p2 >> 32 ^ p2) & M; p7 = (p7 << 32 ^ p7) & M; p1 = (p1 >> 32 ^ p1) & M; p6 = (p6 << 32 ^ p6) & M
    p3 = (p3 << 16 ^ p3) & M; p8 = (p8 << 16 ^ p8) & M; p6 = (p6 >> 16 ^ p6) & M; p2 = (p2 >> 16 ^ p2) & M
    p5 = (p5 >> 16 ^ p5) & M; p1 = (p1 >> 16 ^ p1) & M; p7 = (p7 << 16 ^ p7) & M; p4 = (p4 << 16 ^ p4) & M
    a = p7 & 0xff000000000000
    b = ((p7 & 0xff000000000000ff) ^ (p1 & 0xff00) ^ (p3 & 0xff000000) ^ (p5 & 0xff0000000000)) >> 8
    c = (((p2 & 0xff) ^ (p4 & 0xff0000) ^ (p6 & 0xff00000000)) << 8) & M
    d = ((p8 << 8 ^ p8) & M) & 0xff00000000000000
    e = (p1 & 0xff) ^ (p3 & 0xff0000) ^ (p5 & 0xff00000000) ^ (p2 & 0xff00) ^ (p4 & 0xff000000) ^ (p6 & 0xff0000000000)
    return (a ^ b ^ c ^ d ^ e) & M


def mix(a, b):
    return _shuf(*[T1[(a >> (8 * i)) & 0xff] & b for i in range(8)])


def name_hash(s):
    h = 0x8040201008040201
    for ch in reversed(s.encode("latin-1")):
        c = ch - 256 if ch > 127 else ch
        h = mix(T2[c % 256 if c >= 0 else c + 256 if False else c], h) if c >= 0 else mix(T2[c], h)
    return h


MESSAGE_SEED = 0x6d451003fb4b172e


def message_symbol(name):
    return mix(MESSAGE_SEED, name_hash(name))
