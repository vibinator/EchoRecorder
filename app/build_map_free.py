"""Builds map_free.py: where players' heads have been in saved replays of the four combat maps, in half-metre cubes.
That is the one thing known about a place in a map that says it is inside the map and open (the 3D replay viewer's
map models have no ceilings and their objects are hollow: see camera_director.py). The camera director stands its
camera behind a player only in such cubes, and only with a line to the player through such cubes.

    python build_map_free.py count [processes, 4] [replays per map at most, all]
        reads the saved replays of each map (<replays>/<map>/*.echoreplay), newest first, and writes, per map, in how
        many of them each cube was visited: build/free_space/free_<map>.pkl. In rounds of 1,000 replays a map, saved
        after each: a run that is stopped goes on where it was, and replays recorded since are added by running it
        again. Left out: the 10 fullest matches of each map (the camera simulation is run on those - a test must not
        have seen itself). About 5-7 minutes for 1,000 replays, at the lowest priority; all of them (28,000 on
        2026-11-13) took 3 hours beside other work.
    python build_map_free.py rooms [replays per map, 1500] [processes, 4]
        the same for the WAR ROOMS, the two rooms 250 m outside each map where the teams wait before a round (about
        30 x 30 x 6 m each): build/free_space/rooms_<map>.pkl. For the camera of the recorder's own there
        (camera_director.Director.war_room). About 10 minutes a map.
    python build_map_free.py pack [line: replays at least, 8] [stand: replays at least, 20] [1: stand only where all
                                  six neighbours may be passed, 1]
        packs those counts into map_free.py beside this script: per map two grids of bits - `any` (a line of sight
        may pass through the cube) and `sure` (a camera may stand in it) - and the same for each of its war rooms
        (the cubes outside the map that touch one another make a room; 8 and 20 replays of 1,500).

What the numbers mean (2026-11-13, "more saved matches the better"). The first map was from the 600 newest replays a
map with 2 replays for a line and 5 to stand. From all of them (6,700-7,400 a map) 423,000-807,000 cubes were visited
at all - but the ones seen in a handful of replays reach 130 m out, far outside the maps (players the game put
somewhere odd, or who got out): with 2 / 5 the Dyson grid is 260 m long, with 15 / 40 it is 105 m, the map itself.
With 8 / 20 - four times the evidence the first map asked for - there is still more room than the first map knew
(Dyson: 239,000 cubes to stand in, where it had 135,000), and in 16 simulated matches the camera was behind its
player 84.5 % of the time and cut every 6.8 s, where with the first map it was 83.2 % and 6.2 s (4 / 10: 85.2 %,
6.9 s; 15 / 40: 84.0 %, 6.7 s).
"""
import base64
import glob
import json
import math
import os
import pickle
import sys
import time
import zipfile
import zlib
from array import array

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
IN_RECORDER = os.path.isfile(os.path.join(HERE, "APICapture.py"))  # (else: the standalone camera project)
COUNTS = os.path.join(PROJECT, "build", "free_space") if IN_RECORDER else os.path.join(HERE, "free_space")


def replay_folder():
    """Where the saved replays are: the recorder's replay folder, or in the standalone camera project the one
    ecranked_paths.py names (data/Replays, or under the ECRANKED_DIR folder)."""
    sys.path.insert(0, HERE)
    if IN_RECORDER:
        import APICapture
        APICapture.LOG_FILE = None
        return APICapture.replay_root()
    import ecranked_paths
    return ecranked_paths.subdir("Replays")
VOXEL = 0.5
MAP_RADIUS = 150.0   # (camera_director.MAP_RADIUS: further out a player is in a war room or the celebration room)
STEP_MOST = 1.2      # metres between two readings (every second frame) that a flying player can cover
ROUND = 1000         # replays a map between two saves of the counts
FAR = 300.0          # ... and nothing is as far out as this
ROOM_ANY, ROOM_SURE = 8, 20   # replays a cube of a war room must have been visited in: for a line to pass, to stand
ROOM_CUBES = 800     # a room has at least this many cubes (smaller clusters are strays)
CELEBRATION = (187.0, -12.0, 31.0)  # the middle of the celebration room (APICapture.ROOM_CENTRE): not a war room


def room_key(x, y, z):
    return (int(math.floor(x / VOXEL)) + 512) | (int(math.floor(y / VOXEL)) + 512) << 11 | (int(math.floor(z / VOXEL)) + 512) << 22


def visit_rooms(path):
    """The cubes OUTSIDE the map visited in one replay (the war rooms, where the teams wait; the celebration room),
    as an array of keys."""
    try:
        import psutil
        psutil.Process().nice(psutil.IDLE_PRIORITY_CLASS)
    except Exception:
        pass
    seen = set()
    try:
        with zipfile.ZipFile(path) as z:
            data = z.read([n for n in z.namelist() if n.endswith(".echoreplay")][0])
    except Exception:
        return array("Q")
    last = {}
    for i, ln in enumerate(data.split(b"\n")):
        if i % 2 or b"\t" not in ln:
            continue
        try:
            f = json.loads(ln.split(b"\t", 1)[1])
        except ValueError:
            continue
        for team in (f.get("teams") or [])[:2]:
            for p in team.get("players") or []:
                pos = (p.get("head") or {}).get("position")
                if not isinstance(pos, list) or len(pos) != 3 or not any(pos):
                    continue
                uid = p.get("userid")
                r2 = pos[0] * pos[0] + pos[1] * pos[1] + pos[2] * pos[2]
                if r2 <= MAP_RADIUS * MAP_RADIUS or r2 > FAR * FAR:
                    last.pop(uid, None)
                    continue
                was = last.get(uid)
                last[uid] = pos
                seen.add(room_key(*pos))
                if was is not None:
                    d = math.dist(pos, was)
                    if 0.25 < d <= STEP_MOST:
                        n = int(d / 0.25) + 1
                        for k in range(1, n):
                            seen.add(room_key(was[0] + (pos[0] - was[0]) * k / n, was[1] + (pos[1] - was[1]) * k / n,
                                              was[2] + (pos[2] - was[2]) * k / n))
    return array("Q", seen)


def count_rooms(per, procs):
    import multiprocessing
    from collections import Counter
    root = replay_folder()
    os.makedirs(COUNTS, exist_ok=True)
    with multiprocessing.Pool(procs) as pool:
        for folder in MAPS:
            t0 = time.time()
            paths = sorted(glob.glob(os.path.join(root, folder, "*.echoreplay")), key=os.path.getmtime, reverse=True)
            paths = [p for p in paths if os.path.getsize(p) > 3_000_000][:per]
            counts = Counter()
            for keys in pool.imap_unordered(visit_rooms, paths, chunksize=2):
                counts.update(keys)
            with open(os.path.join(COUNTS, f"rooms_{folder}.pkl"), "wb") as fh:
                pickle.dump({"voxel": VOXEL, "replays": len(paths), "counts": dict(counts)}, fh)
            print(f"{folder}: {len(paths)} replays, {len(counts)} cubes visited outside the map ({sum(1 for v in counts.values() if v >= ROOM_ANY)} "
                  f"in {ROOM_ANY} replays or more); {time.time() - t0:.0f} s", flush=True)
MAPS = {"dyson": "mpl_combat_dyson", "combustion": "mpl_combat_combustion", "fission": "mpl_combat_fission", "surge": "mpl_combat_gauss"}


def key_of(x, y, z):
    return (int(math.floor(x / VOXEL)) + 400) | (int(math.floor(y / VOXEL)) + 400) << 10 | (int(math.floor(z / VOXEL)) + 400) << 20


def visit(path):
    """The cubes visited in one replay, as an array of keys (each once): every cube a head was read in, and the
    straight bits between two readings of the same player a fifteenth of a second apart."""
    try:
        import psutil
        psutil.Process().nice(psutil.IDLE_PRIORITY_CLASS)
    except Exception:
        pass
    seen = set()
    name = os.path.basename(path)
    try:
        with zipfile.ZipFile(path) as z:
            data = z.read([n for n in z.namelist() if n.endswith(".echoreplay")][0])
    except Exception:
        return name, array("I")
    last = {}
    for i, ln in enumerate(data.split(b"\n")):
        if i % 2 or b"\t" not in ln:
            continue
        try:
            f = json.loads(ln.split(b"\t", 1)[1])
        except ValueError:
            continue
        for team in (f.get("teams") or [])[:2]:
            for p in team.get("players") or []:
                pos = (p.get("head") or {}).get("position")
                if not isinstance(pos, list) or len(pos) != 3 or not any(pos):  # (0, 0, 0: not loaded in yet)
                    continue
                uid = p.get("userid")
                if pos[0] * pos[0] + pos[1] * pos[1] + pos[2] * pos[2] > MAP_RADIUS * MAP_RADIUS:
                    last.pop(uid, None)
                    continue
                was = last.get(uid)
                last[uid] = pos
                seen.add(key_of(*pos))
                if was is not None:
                    d = math.dist(pos, was)
                    if 0.25 < d <= STEP_MOST:
                        n = int(d / 0.25) + 1
                        for k in range(1, n):
                            seen.add(key_of(was[0] + (pos[0] - was[0]) * k / n, was[1] + (pos[1] - was[1]) * k / n,
                                            was[2] + (pos[2] - was[2]) * k / n))
    return name, array("I", seen)


def count(procs, most):
    import multiprocessing
    from collections import Counter
    root = replay_folder()
    skip = set()
    try:  # the matches the simulations are run on are left out: they must not have seen themselves
        import camera_sim
        skip = {os.path.basename(p) for p in camera_sim.fullest(10)}
    except Exception as e:
        print("could not list the simulation's matches:", e)
    os.makedirs(COUNTS, exist_ok=True)
    todo = {}
    for folder in MAPS:
        paths = sorted(glob.glob(os.path.join(root, folder, "*.echoreplay")), key=os.path.getmtime, reverse=True)
        todo[folder] = [p for p in paths if os.path.basename(p) not in skip and os.path.getsize(p) > 3_000_000][:most]
    with multiprocessing.Pool(procs) as pool:
        while True:
            busy = False
            for folder, paths in todo.items():
                t0 = time.time()
                target = os.path.join(COUNTS, f"free_{folder}.pkl")
                done, counts = [], Counter()
                if os.path.isfile(target):
                    with open(target, "rb") as fh:
                        d = pickle.load(fh)
                    done, counts = list(d.get("done", [])), Counter(d["counts"])
                    if not done and d.get("replays"):
                        print(f"{folder}: {target} does not say which replays it was counted from - move it away to count anew")
                        continue
                had = set(done)
                part = [p for p in paths if os.path.basename(p) not in had][:ROUND]
                if not part:
                    continue
                busy = True
                for name, keys in pool.imap_unordered(visit, part, chunksize=2):
                    counts.update(keys)
                    done.append(name)
                with open(target + ".tmp", "wb") as fh:
                    pickle.dump({"voxel": VOXEL, "replays": len(done), "done": done, "counts": dict(counts)}, fh)
                os.replace(target + ".tmp", target)
                print(f"{folder}: {len(done)} of {len(paths)} replays, {len(counts)} cubes visited ({sum(1 for v in counts.values() if v >= 8)} "
                      f"in 8 replays or more, {sum(1 for v in counts.values() if v >= 20)} in 20 or more); {time.time() - t0:.0f} s", flush=True)
            if not busy:
                break


def pack(any_least, sure_least, erode, src=COUNTS, dst=HERE):
    out = ['"""Generated by build_map_free.py - do not edit. Where players\' heads have been in saved replays of the four combat',
           f'maps, in half-metre cubes: `any` (in {any_least} replay{"s" if any_least > 1 else ""} or more: a line of sight may pass), '
           f'`sure` (in {sure_least} or more' + (", all six neighbours in `any`" if erode else "") + ': a camera may stand there)."""',
           "import base64", "import zlib", "", f"VOXEL = {VOXEL}", "GRIDS = {"]
    def grids(cubes, sure):
        """(lowest cube, cubes each way, the cubes as bits, those of them a camera may stand in as bits, how many)"""
        lo = [min(c[i] for c in cubes) for i in range(3)]
        shape = [max(c[i] for c in cubes) - lo[i] + 1 for i in range(3)]
        size = (shape[0] * shape[1] * shape[2] + 7) // 8
        bits_any, bits_sure, n_sure = bytearray(size), bytearray(size), 0
        for (x, y, z), v in cubes.items():
            i = ((x - lo[0]) * shape[1] + (y - lo[1])) * shape[2] + (z - lo[2])
            bits_any[i >> 3] |= 1 << (i & 7)
            if v >= sure and (not erode or all(c in cubes for c in ((x + 1, y, z), (x - 1, y, z), (x, y + 1, z), (x, y - 1, z),
                                                                     (x, y, z + 1), (x, y, z - 1)))):
                bits_sure[i >> 3] |= 1 << (i & 7)
                n_sure += 1
        return lo, shape, bits_any, bits_sure, n_sure

    def lines(key, b, indent):
        text = base64.b64encode(zlib.compress(bytes(b), 9)).decode("ascii")
        pad = " " * indent
        return f'{pad}"{key}": (\n' + "\n".join(f'{pad}    "{text[i:i + 100]}"' for i in range(0, len(text), 100)) + f"\n{pad}),"

    for folder, name in MAPS.items():
        with open(os.path.join(src, f"free_{folder}.pkl"), "rb") as fh:
            d = pickle.load(fh)
        cubes = {}
        for k, v in d["counts"].items():
            if v >= any_least:
                cubes[((k & 1023) - 400, (k >> 10 & 1023) - 400, (k >> 20 & 1023) - 400)] = v
        lo, shape, bits_any, bits_sure, n_sure = grids(cubes, sure_least)
        out.append(f'    "{name}": {{"lo": {lo}, "shape": {shape}, "replays": {d["replays"]}, "cubes": {len(cubes)}, "sure_cubes": {n_sure},')
        out += [lines("any", bits_any, 8), lines("sure", bits_sure, 8)]
        print(f"{name}: {len(cubes)} cubes a line may pass, {n_sure} a camera may stand in; grid {shape}")
        # the war rooms: the cubes outside the map that touch one another make a room; the small ones are strays, the one
        # round CELEBRATION is the celebration room (it has shots of its own)
        out.append('        "rooms": [')
        rooms_file = os.path.join(src, f"rooms_{folder}.pkl")
        if os.path.isfile(rooms_file):
            with open(rooms_file, "rb") as fh:
                r = pickle.load(fh)
            far = {((k & 2047) - 512, (k >> 11 & 2047) - 512, (k >> 22 & 2047) - 512): v for k, v in r["counts"].items() if v >= ROOM_ANY}
            left = set(far)
            while left:
                start = left.pop()
                room, todo = [start], [start]
                while todo:
                    x, y, z = todo.pop()
                    for n in ((x + dx, y + dy, z + dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)):
                        if n in left:
                            left.remove(n)
                            room.append(n)
                            todo.append(n)
                mid = [sum(c[i] for c in room) / len(room) * VOXEL for i in range(3)]
                if len(room) < ROOM_CUBES or math.dist(mid, CELEBRATION) < 45.0:
                    continue
                rlo, rshape, rany, rsure, rn = grids({c: far[c] for c in room}, ROOM_SURE)
                out.append(f'            {{"lo": {rlo}, "shape": {rshape}, "middle": {[round(m, 1) for m in mid]}, "replays": {r["replays"]}, '
                           f'"cubes": {len(room)}, "sure_cubes": {rn},')
                out += [lines("any", rany, 16), lines("sure", rsure, 16), "            },"]
                print(f"   war room round {[round(m) for m in mid]}: {len(room)} cubes, {rn} a camera may stand in ({r['replays']} replays)")
        out += ["        ],", "    },"]
    out += ["}", "_cache = {}", "", "",
            "def grid(map_name):",
            '    """(lowest cube, cubes each way, bits of `any`, bits of `sure`) of that map, or None"""',
            "    if map_name not in _cache:",
            "        g = GRIDS.get(map_name)",
            '        _cache[map_name] = None if g is None else (tuple(g["lo"]), tuple(g["shape"]), zlib.decompress(base64.b64decode(g["any"])),',
            '                                                   zlib.decompress(base64.b64decode(g["sure"])))',
            "    return _cache[map_name]", "", "",
            "def rooms(map_name):",
            '    """the war rooms of that map, each as grid() gives the map - an empty list when there are none"""',
            '    key = ("rooms", map_name)',
            "    if key not in _cache:",
            '        _cache[key] = [(tuple(r["lo"]), tuple(r["shape"]), zlib.decompress(base64.b64decode(r["any"])),',
            '                        zlib.decompress(base64.b64decode(r["sure"]))) for r in (GRIDS.get(map_name) or {}).get("rooms", ())]',
            "    return _cache[key]", ""]
    target = os.path.join(dst, "map_free.py")
    with open(target, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(out))
    print(f"wrote {target} ({os.path.getsize(target) // 1024} KB)")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["count"]:
        count(int(args[1]) if len(args) > 1 else 4, int(args[2]) if len(args) > 2 else 10 ** 9)
    elif args[:1] == ["rooms"]:
        count_rooms(int(args[1]) if len(args) > 1 else 1500, int(args[2]) if len(args) > 2 else 4)
    elif args[:1] == ["pack"]:
        pack(int(args[1]) if len(args) > 1 else 8, int(args[2]) if len(args) > 2 else 20, (args[3] if len(args) > 3 else "1") == "1")
    else:
        raise SystemExit(__doc__)
