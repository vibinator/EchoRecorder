"""Finds the game's own fixed spectator cameras on each combat map, from saved replays.

    python build_static_cameras.py            (writes static_cameras.json next to this file; build_map_geometry.py
                                               puts it into map_geometry.py)

The game's spectator camera (-spectatorstream) spends much of a match on fixed cameras that the level's makers
placed: its position does not change at all for seconds on end. Every position that was held for HOLD seconds or
more in the replays is such a camera - a place that is certainly inside the map and has a view worth showing. The
camera director uses them for its occasional still shots (a camera placed from the map models alone ended up above
ceilings, outside the map and inside objects: the models are open-topped shells).

Only replays recorded before the recorder started moving the camera itself (CUTOFF) are read, and only camera
positions inside the map (MAP_RADIUS).
"""
import glob
import json
import os
import re
import sys
import time
import zipfile
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ecranked_paths  # noqa: E402

MAPS = {"dyson": "mpl_combat_dyson", "combustion": "mpl_combat_combustion", "fission": "mpl_combat_fission",
        "surge": "mpl_combat_gauss"}
CUTOFF = datetime(2026, 11, 12, 2, 0).timestamp()   # the first camera test was at 02:21 that day
REPLAYS = 80
HOLD = 2.0            # seconds without any change of position
MAP_RADIUS = 150.0
POS = re.compile(rb'"vr_position":\[(-?[\d.eE+-]+),(-?[\d.eE+-]+),(-?[\d.eE+-]+)\]')
FWD = re.compile(rb'"vr_forward":\[(-?[\d.eE+-]+),(-?[\d.eE+-]+),(-?[\d.eE+-]+)\]')
FRAMERATE = 30


def cameras_of(path):
    """(position, seconds held, forward at the start, forward at the end) of every fixed camera run in one replay."""
    try:
        with zipfile.ZipFile(path) as z:
            name = [n for n in z.namelist() if n.endswith(".echoreplay")][0]
            lines = z.read(name).split(b"\n")
    except (OSError, zipfile.BadZipFile, IndexError):
        return []
    runs, cur, count, first, last = [], None, 0, None, None
    for ln in lines:
        m = POS.search(ln)
        if m is None:
            continue
        key = m.group(0)
        if key == cur:
            count += 1
            last = ln
            continue
        if cur is not None and count >= HOLD * FRAMERATE:
            runs.append((cur, count, first, last))
        cur, count, first, last = key, 1, ln, ln
    if cur is not None and count >= HOLD * FRAMERATE:
        runs.append((cur, count, first, last))
    out = []
    for key, count, first, last in runs:
        pos = tuple(float(x) for x in POS.search(key).groups())
        if sum(x * x for x in pos) ** 0.5 > MAP_RADIUS:
            continue
        f0, f1 = FWD.search(first), FWD.search(last)
        if f0 and f1:
            out.append((pos, count / FRAMERATE, tuple(float(x) for x in f0.groups()), tuple(float(x) for x in f1.groups())))
    return out


def main():
    result = {}
    for folder, mapname in MAPS.items():
        files = [f for f in glob.glob(os.path.join(ecranked_paths.subdir("Replays"), folder, "*.echoreplay"))
                 if os.path.getmtime(f) < CUTOFF]
        files = sorted(files, key=os.path.getmtime, reverse=True)[:REPLAYS]
        # position rounded to 0.1 m -> [seconds, uses, replays, uses where the camera turned, sum of where it looked]
        spots = {}
        began = time.time()
        for i, f in enumerate(files):
            seen = set()
            for pos, secs, f0, f1 in cameras_of(f):
                key = tuple(round(x, 1) for x in pos)
                s = spots.setdefault(key, [0.0, 0, 0, 0, [0.0, 0.0, 0.0]])
                s[0] += secs
                s[1] += 1
                s[3] += sum(a * b for a, b in zip(f0, f1)) < 0.999  # more than ~2.5 degrees between start and end
                for i3 in range(3):  # where it looks, weighted by how long: the view its makers gave it
                    s[4][i3] += (f0[i3] + f1[i3]) * secs
                if key not in seen:
                    seen.add(key)
                    s[2] += 1
        # a camera the level's makers placed is used in many matches; a spot seen in one replay only is a chance stop
        kept = sorted(((k, v) for k, v in spots.items() if v[2] >= 3), key=lambda kv: -kv[1][0])
        result[mapname] = []
        for k, v in kept:
            n = sum(x * x for x in v[4]) ** 0.5
            # "spread": 1 = it always looks the same way, towards 0 = it looks all around (it turns with the players)
            spread = n / (2 * v[0]) if v[0] else 0.0
            result[mapname].append({"pos": list(k), "seconds": round(v[0], 1), "uses": v[1], "replays": v[2],
                                    "turns": round(v[3] / max(1, v[1]), 2),
                                    "looks": [round(x / n, 3) for x in v[4]] if n > 1e-6 else [0.0, 0.0, 1.0],
                                    "same_way": round(spread, 2)})
        print(f"{folder:10s} {len(files)} replays in {time.time() - began:.0f}s: {len(spots)} held positions, "
              f"{len(kept)} used in 3+ replays; the camera stood on those for "
              f"{sum(v[0] for _, v in kept) / 60:.0f} of {sum(v[0] for v in spots.values()) / 60:.0f} min held in all")
        for c in result[mapname][:6]:
            print(f"{'':10s}   {tuple(c['pos'])}: {c['seconds']:.0f}s in {c['uses']} uses, {c['replays']} replays, turned in "
                  f"{100 * c['turns']:.0f}% of them; looks towards {tuple(c['looks'])} (same way {c['same_way']})")
    target = os.path.join(HERE, "static_cameras.json")
    with open(target, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    print("wrote", target)


if __name__ == "__main__":
    main()
