"""Disassemble a range of echovr.exe by RVA, resolving RIP-relative string operands.
python -I disasm_range.py <exe> <rva_hex> <len_hex>"""
import struct
import sys

import capstone

data = open(sys.argv[1], "rb").read()
rva, length = int(sys.argv[2], 16), int(sys.argv[3], 16)
e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
nsec = struct.unpack_from("<H", data, e_lfanew + 6)[0]
opt_size = struct.unpack_from("<H", data, e_lfanew + 20)[0]
sec_off = e_lfanew + 24 + opt_size
secs = []
for i in range(nsec):
    o = sec_off + i * 40
    vsize, va, rsize, raw = struct.unpack_from("<IIII", data, o + 8)
    secs.append((va, max(vsize, rsize), raw))


def rva2off(r):
    for va, size, raw in secs:
        if va <= r < va + size:
            return raw + (r - va)
    return None


def cstring(r):
    off = rva2off(r)
    if off is None:
        return None
    end = data.find(b"\0", off, off + 80)
    s = data[off:end if end != -1 else off + 80]
    if s and all(32 <= c < 127 for c in s):
        return s.decode()
    return None


off = rva2off(rva)
md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
md.detail = True
for ins in md.disasm(data[off:off + length], 0x140000000 + rva):
    note = ""
    for op in ins.operands:
        if op.type == capstone.x86.X86_OP_MEM and op.mem.base == capstone.x86.X86_REG_RIP:
            target = ins.address + ins.size + op.mem.disp - 0x140000000
            s = cstring(target)
            note = f"   ; rva 0x{target:x}" + (f' "{s}"' if s else "")
        elif op.type == capstone.x86.X86_OP_IMM and ins.mnemonic.startswith("call"):
            note = f"   ; -> rva 0x{op.imm - 0x140000000:x}"
    print(f"{ins.address - 0x140000000:08x}  {ins.bytes.hex(' '):28s} {ins.mnemonic:8s} {ins.op_str}{note}")
