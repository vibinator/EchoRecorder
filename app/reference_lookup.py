"""Quick lookup for every hex value / name collected from Echo VR.

    python reference_lookup.py 0xe32dc7c8d08948b5      -> rifle (weapon symbol; seen in kills)
    python reference_lookup.py rifle                    -> the name's hash and every table row that mentions it
    python reference_lookup.py f80860                   -> the code address / offset rows that contain it

Reads the CSV files in reference/ (made by build_reference.py, or unpacked from the single-file build) and the
echo-symbols name list (reference/data/echo_vr-pc.json, CC0, 76,000 Echo VR PC names). Also used by the window's
"Hex lookup" button.
"""
import csv
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)  # also works under python -I
import ecranked_paths  # noqa: E402

REF = ecranked_paths.subdir("reference")  # <data root>/reference (default E:/ECRanked/reference)
TABLES = ("weapon_symbols.csv", "message_types.csv", "functions.csv", "memory_layout.csv", "message_layouts.csv",
          "hex_values.csv", "unknown_values.csv")

# CSymbol64 (github.com/Dualgame/echo-symbols): lets a typed name be turned into its hash
_P, _M = 0x95AC9329AC4BC9B5, (1 << 64) - 1


def _clmul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a <<= 1
        b >>= 1
    return r & _M


_TABLE = None


def csymbol64(name):
    global _TABLE
    if _TABLE is None:
        _TABLE = [_clmul(_P, 2 * i) for i in range(256)]
    h = _M
    for c in name.encode("ascii", "ignore"):
        if 0x41 <= c <= 0x5A:
            c += 32
        h = ((h << 8) & _M) ^ _TABLE[h >> 56] ^ c
    return h


_cache = {}


def _load():
    if _cache:
        return _cache
    rows = []
    for name in TABLES:
        try:
            with open(os.path.join(REF, name), encoding="utf-8", newline="") as f:
                reader = csv.reader(f)
                header = next(reader, [])
                for r in reader:
                    rows.append((name, header, r))
        except OSError:
            pass
    try:
        with open(os.path.join(REF, "data", "hash_lookup.json"), encoding="utf-8") as f:
            names = json.load(f)  # all games (echo-symbols, CC0): 203,717 CSymbol64 hashes
    except (OSError, ValueError):
        names = {}
    try:
        with open(os.path.join(REF, "data", "wwise_lookup.json"), encoding="utf-8") as f:
            sounds = json.load(f)  # Wwise 32-bit ids -> sound names
    except (OSError, ValueError):
        sounds = {}
    _cache.update(rows=rows, names=names, sounds=sounds)
    return _cache


def lookup(text, limit=40):
    """List of result lines for a hex value, address, offset or name."""
    text = text.strip()
    if not text:
        return ["Type a hex value (0x...), a code address / offset, or a name (rifle, GameFireGun ...)."]
    data = _load()
    out = []
    bare = text.lower().removeprefix("0x")
    isHex = bool(re.fullmatch(r"[0-9a-f]{3,16}", bare))
    if isHex and len(bare) == 16:
        key = "0x" + bare
        if key in data["names"]:
            out.append(f"{key} = {data['names'][key]}   (echo-symbols name list)")
    if isHex and len(bare) == 8:
        for key in (bare, "0x" + bare):
            if key in data["sounds"]:
                out.append(f"0x{bare} = {data['sounds'][key]}   (Wwise sound id, echo-symbols)")
                break
    if not isHex:
        h = csymbol64(text) if text.isascii() else None
        if h is not None:
            known = data["names"].get(f"0x{h:016x}")
            out.append(f"name hash of '{text}' = 0x{h:016x}" + ("   (in the name list)" if known else ""))
    needle = text.lower()
    needles = {needle, bare}
    if isHex:
        needles.add("0x" + bare)
    seen = 0
    for table, header, row in data["rows"]:
        line = " | ".join(row).lower()
        if any(n and n in line for n in needles):
            out.append(f"[{table[:-4]}] " + "; ".join(f"{h}={v}" for h, v in zip(header, row) if v))
            seen += 1
            if seen >= limit:
                out.append(f"... more than {limit} rows - type more of the value")
                break
    if isHex and len(bare) == 16 and not out:
        out.append(f"0x{bare}: not known - listed in reference/unknown_values.csv if it was seen, otherwise new")
    if not out:
        out.append("no match")
    return out


if __name__ == "__main__":
    for arg in sys.argv[1:] or ["--help"]:
        if arg in ("-h", "--help"):
            print(__doc__)
            continue
        print(f"== {arg}")
        print("\n".join(lookup(arg)))
