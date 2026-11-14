"""Structure explorer for EchoEventLog payloads.  python explore.py <name-substring> [logfile]"""
import collections
import glob
import json
import struct
import sys

want = sys.argv[1]
paths = [sys.argv[2]] if len(sys.argv) > 2 else glob.glob(r"C:\Users\mjvib\AppData\Local\EchoEventLog\events-*.jsonl")
rows = []
for p in paths:
    with open(p, "rb") as f:
        for line in f:
            if want.encode() not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if want in d["name"]:
                rows.append((d["t"], d["peer"], bytes.fromhex(d["hex"]), d["size"]))
print(f"{len(rows)} messages of '{want}'; sizes: {collections.Counter(r[3] for r in rows).most_common(5)}")
if not rows:
    sys.exit()
size = collections.Counter(r[3] for r in rows).most_common(1)[0][0]
rows = [r for r in rows if r[3] == size and len(r[2]) == size]
print(f"analysing {len(rows)} of size {size}; peers: {collections.Counter(r[1] for r in rows).most_common(4)}")
for off in range(0, size - 3, 4):
    vals = [struct.unpack_from("<I", r[2], off)[0] for r in rows]
    c = collections.Counter(vals)
    fl = [struct.unpack_from("<f", r[2], off)[0] for r in rows[:6]]
    fl_ok = all(abs(x) < 1e7 and (x == 0 or abs(x) > 1e-6) for x in fl)
    top = ", ".join(f"{v:#x}x{n}" for v, n in c.most_common(4))
    print(f"+{off:#04x} distinct={len(c):5} min={min(vals):#x} max={max(vals):#x}  top: {top}"
          + ("  as float: " + " ".join(f"{x:.2f}" for x in fl) if fl_ok and len(c) > 1 else ""))
print("first 5 payloads:")
for t, peer, b, s in rows[:5]:
    print(f"  t={t} peer={peer} {b.hex()}")
