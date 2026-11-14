"""Find stat-name strings in echovr.exe and the code that references them (RIP-relative LEA).
Usage: python -I scan_stat_strings.py <echovr.exe> [regex]
Prints: file offset, RVA, string, and the RVAs of instructions that reference it."""
import re
import struct
import sys

path = sys.argv[1]
pattern = sys.argv[2] if len(sys.argv) > 2 else r"Combat[A-Z][A-Za-z]+"
data = open(path, "rb").read()

# --- minimal PE parse ---
e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
nsec = struct.unpack_from("<H", data, e_lfanew + 6)[0]
opt_size = struct.unpack_from("<H", data, e_lfanew + 20)[0]
sec_off = e_lfanew + 24 + opt_size
sections = []
for i in range(nsec):
    o = sec_off + i * 40
    name = data[o:o + 8].rstrip(b"\0").decode(errors="replace")
    vsize, va, rsize, raw = struct.unpack_from("<IIII", data, o + 8)
    chars = struct.unpack_from("<I", data, o + 36)[0]
    sections.append((name, va, vsize, raw, rsize, chars))


def off2rva(off):
    for name, va, vsize, raw, rsize, chars in sections:
        if raw <= off < raw + rsize:
            return va + (off - raw)
    return None


def rva2off(rva):
    for name, va, vsize, raw, rsize, chars in sections:
        if va <= rva < va + max(vsize, rsize):
            return raw + (rva - va)
    return None


exec_secs = [s for s in sections if s[5] & 0x20000000]  # IMAGE_SCN_MEM_EXECUTE

# --- strings ---
rx = re.compile(rb"\x00(" + pattern.encode() + rb")\x00")
hits = [(m.start() + 1, m.group(1).decode()) for m in rx.finditer(data)]
print(f"{len(hits)} strings match /{pattern}/")

# --- xrefs: scan exec sections for LEA r64,[rip+disp32] (REX.W 8D modrm with mod=00 rm=101) ---
targets = {off2rva(off): s for off, s in hits}
xrefs = {rva: [] for rva in targets}
for name, va, vsize, raw, rsize, chars in exec_secs:
    code = data[raw:raw + rsize]
    i = 0
    n = len(code)
    while i < n - 7:
        b = code[i]
        if 0x48 <= b <= 0x4F and code[i + 1] == 0x8D:
            modrm = code[i + 2]
            if (modrm & 0xC7) == 0x05:
                disp = struct.unpack_from("<i", code, i + 3)[0]
                tgt = va + i + 7 + disp
                if tgt in xrefs:
                    xrefs[tgt].append(va + i)
                i += 7
                continue
        i += 1

for off, s in sorted(hits, key=lambda h: h[1]):
    rva = off2rva(off)
    refs = ", ".join(f"0x{r:x}" for r in xrefs.get(rva, [])[:12])
    print(f"file 0x{off:08x} rva 0x{rva:08x}  {s:40s}  refs[{len(xrefs.get(rva, []))}]: {refs}")
