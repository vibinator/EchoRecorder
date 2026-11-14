"""Builds map_geometry.py: what the camera director knows about the four combat maps.

    python build_static_cameras.py          (first, when the fixed cameras should be found afresh)
    python build_map_geometry.py            (needs numpy; only to rebuild - the recorder itself does not need it)

1. Walls, as a guess at whether two points can see each other. Source: third_party/replay_stats_maps/*.glb - the map
   models of the 3D replay viewer (github.com/vibinator/EchoCombat-Replay-Stats, app/frontend/public/maps3d). They
   are in the game's own coordinates (98-99 % of the places players have been lie over the model on Combustion,
   Fission and Surge). Every triangle is sampled into a grid of CELL-metre cells; a cell that holds any surface is
   solid. Cells where players have actually been are cleared again. Checked with real kills: a killer nearly always
   has a clear line to the victim, so the share of kills with a clear line is printed per map, and the share for
   random enemy pairs, which must be clearly lower or the grid tells us nothing.
   LIMITS (seen live, match E7F3D560, 2026-11-12): the models are open-topped shells - no ceilings, hollow objects.
   A camera placed "in open space" by this grid stood above the roof, outside the map and inside a pillar. So the
   grid is only used for guesses between points that are known to be inside the map (players, fixed cameras).
2. The game's own fixed spectator cameras per map (static_cameras.json, from build_static_cameras.py).
3. The payload routes and capture point centres measured for the replay viewer (backend/stats/map_objects.py).
"""
import base64
import glob
import json
import math
import os
import struct
import sys
import zipfile
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ecranked_paths  # noqa: E402

MODELS = os.path.join(os.path.dirname(HERE), "third_party", "replay_stats_maps")
if not os.path.isdir(MODELS):
    MODELS = os.path.join(HERE, "maps3d")  # (the standalone camera project: the models in a folder beside this file)
CELL = 0.5                 # metres
SAMPLE = 0.2               # triangles are sampled this densely
SKIP_MATERIALS = {"Capture Point Transparent"}  # not a wall: the glowing volume of the capture point
MAPS = {"dyson": "mpl_combat_dyson", "combustion": "mpl_combat_combustion", "fission": "mpl_combat_fission",
        "surge": "mpl_combat_gauss"}
REPLAYS_PER_MAP = 12
MAP_RADIUS = 150.0         # players further from the origin are not in the map (war rooms, celebration room)


def load_glb(path):
    b = open(path, "rb").read()
    off, chunks = 12, []
    while off < len(b):
        n, _ = struct.unpack_from("<II", b, off)
        chunks.append(b[off + 8: off + 8 + n])
        off += 8 + n
    g, binc = json.loads(chunks[0]), chunks[1]

    def acc(i):
        a = g["accessors"][i]
        bv = g["bufferViews"][a["bufferView"]]
        comp = {5120: "i1", 5121: "u1", 5122: "<i2", 5123: "<u2", 5125: "<u4", 5126: "<f4"}[a["componentType"]]
        n = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[a["type"]]
        start = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
        item = np.dtype(comp).itemsize * n
        stride = bv.get("byteStride") or item
        if stride != item:
            raw = np.frombuffer(binc, dtype=np.uint8, count=stride * (a["count"] - 1) + item, offset=start)
            idx = (np.arange(a["count"])[:, None] * stride + np.arange(item)[None, :]).ravel()
            arr = np.frombuffer(raw[idx].tobytes(), dtype=comp).reshape(a["count"], n)
        else:
            arr = np.frombuffer(binc, dtype=comp, count=a["count"] * n, offset=start).reshape(a["count"], n)
        if a.get("normalized"):  # the models store positions as 16-bit integers scaled by their node
            arr = arr / float(np.iinfo(np.dtype(comp)).max)
        return arr

    def local(nd):
        if "matrix" in nd:
            return np.array(nd["matrix"], float).reshape(4, 4).T
        t = np.eye(4)
        t[:3, 3] = nd.get("translation", [0, 0, 0])
        x, y, z, w = nd.get("rotation", [0, 0, 0, 1])
        r = np.eye(4)
        r[:3, :3] = [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]
        return t @ r @ np.diag(list(nd.get("scale", [1, 1, 1])) + [1.0])

    tris = []

    def walk(i, parent):
        nd = g["nodes"][i]
        m = parent @ local(nd)
        if "mesh" in nd:
            for pr in g["meshes"][nd["mesh"]]["primitives"]:
                name = g["materials"][pr["material"]]["name"] if "material" in pr else ""
                if pr.get("mode", 4) != 4 or name in SKIP_MATERIALS:
                    continue
                v = acc(pr["attributes"]["POSITION"]).astype(float)
                v = (np.c_[v, np.ones(len(v))] @ m.T)[:, :3]
                ix = acc(pr["indices"]).ravel().astype(np.int64) if "indices" in pr else np.arange(len(v))
                tris.append(v[ix].reshape(-1, 3, 3))
        for c in nd.get("children", []):
            walk(c, m)

    for r in g["scenes"][g.get("scene", 0)]["nodes"]:
        walk(r, np.eye(4))
    return np.concatenate(tris)


def sample_triangles(tris):
    """Points covering every triangle, no further apart than SAMPLE."""
    out = []
    edge = np.maximum(np.linalg.norm(tris[:, 1] - tris[:, 0], axis=1), np.linalg.norm(tris[:, 2] - tris[:, 0], axis=1))
    steps = np.clip(np.ceil(edge / SAMPLE).astype(int), 1, 400)
    for n in np.unique(steps):
        t = tris[steps == n]
        i, j = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij")
        keep = i + j <= n
        u, v = (i[keep] / n)[None, :, None], (j[keep] / n)[None, :, None]
        out.append((t[:, None, 0] * (1 - u - v) + t[:, None, 1] * u + t[:, None, 2] * v).reshape(-1, 3))
    return np.concatenate(out)


def replay_frames(path, step):
    with zipfile.ZipFile(path) as z:
        name = [n for n in z.namelist() if n.endswith(".echoreplay")][0]
        lines = z.read(name).split(b"\n")
    for ln in lines[::step]:
        if b"\t" in ln:
            try:
                yield json.loads(ln.split(b"\t", 1)[1])
            except ValueError:
                pass


def players_of(frame):
    for ti, team in enumerate((frame.get("teams") or [])[:2]):
        for p in team.get("players") or []:
            pos = (p.get("head") or {}).get("position")
            if pos and math.sqrt(sum(x * x for x in pos)) < MAP_RADIUS:
                yield ti, p.get("name"), pos


class Grid:
    def __init__(self, lo, shape, solid):
        self.lo, self.shape, self.solid = np.array(lo, float), shape, solid

    def cell(self, p):
        c = np.floor((np.asarray(p, float) - self.lo) / CELL).astype(int)
        return c if ((c >= 0) & (c < self.shape)).all() else None

    def clear(self, a, b, margin=1.5):
        """No solid cell on the straight line a -> b (`margin` metres at each end are not looked at)."""
        a, b = np.asarray(a, float), np.asarray(b, float)
        d = np.linalg.norm(b - a)
        n = max(2, int(d / (CELL / 2)))
        skip = int(round(margin / (CELL / 2)))
        for k in range(skip, n - skip + 1):
            c = self.cell(a + (b - a) * (k / n))
            if c is not None and self.solid[tuple(c)]:
                return False
        return True


def build(mapname):
    tris = load_glb(os.path.join(MODELS, mapname + ".glb"))
    pts = sample_triangles(tris)
    files = sorted(glob.glob(os.path.join(ecranked_paths.subdir("Replays"), mapname, "*.echoreplay")),
                   key=os.path.getmtime, reverse=True)[:REPLAYS_PER_MAP]
    been = np.array([pos for f in files for fr in replay_frames(f, 6) for _, _, pos in players_of(fr)])
    lo = np.floor(np.minimum(pts.min(0), been.min(0)) - 1.0)
    hi = np.ceil(np.maximum(pts.max(0), been.max(0)) + 1.0)
    shape = np.ceil((hi - lo) / CELL).astype(int)
    solid = np.zeros(shape, dtype=bool)
    c = np.floor((pts - lo) / CELL).astype(int)
    solid[c[:, 0], c[:, 1], c[:, 2]] = True
    raw = int(solid.sum())
    bc = np.floor((been - lo) / CELL).astype(int)
    inside = solid[bc[:, 0], bc[:, 1], bc[:, 2]].mean()
    solid[bc[:, 0], bc[:, 1], bc[:, 2]] = False  # nobody flies through a wall: where players have been is open
    grid = Grid(lo, shape, solid)
    killClear = killN = pairClear = pairN = 0
    rng = np.random.default_rng(1)
    for f in files[:8]:
        prev = None
        for fr in replay_frames(f, 3):
            lk = fr.get("last_kill")
            key = json.dumps(lk, sort_keys=True)
            pl = {name: (ti, pos) for ti, name, pos in players_of(fr)}
            if prev is not None and key != prev and isinstance(lk, dict):
                k, v = pl.get(lk.get("killer")), pl.get(lk.get("killed"))
                if k and v and k[0] != v[0]:
                    killN += 1
                    killClear += grid.clear(k[1], v[1])
            prev = key
            if rng.random() < 0.02:
                blue = [p for t, p in pl.values() if t == 0]
                orange = [p for t, p in pl.values() if t == 1]
                if blue and orange:
                    a, b = blue[rng.integers(len(blue))], orange[rng.integers(len(orange))]
                    if math.dist(a, b) < 60:
                        pairN += 1
                        pairClear += grid.clear(a, b)
    print(f"{mapname:10s} {len(tris):6d} triangles  grid {tuple(int(s) for s in shape)}  solid cells {raw} "
          f"({100 * raw / solid.size:.1f}%)  player positions that were inside a solid cell: {100 * inside:.1f}%")
    print(f"{'':10s} clear line killer->victim: {killClear}/{killN} = {100 * killClear / max(1, killN):.0f}%   "
          f"random enemy pairs: {pairClear}/{pairN} = {100 * pairClear / max(1, pairN):.0f}%")
    packed = np.packbits(solid.ravel())
    return {"lo": [float(x) for x in lo], "shape": [int(s) for s in shape],
            "bits": base64.b64encode(zlib.compress(packed.tobytes(), 9)).decode("ascii"),
            "check": {"kills_clear": killClear, "kills": killN, "pairs_clear": pairClear, "pairs": pairN,
                      "players_in_solid": round(float(inside), 4)}}


def objects():
    """PAYLOAD_ROUTES / CAPTURE_POINTS as measured for the replay viewer (map_objects.py is data only)."""
    scope = {}
    with open(os.path.join(MODELS, "map_objects.py"), encoding="utf-8") as f:
        exec(compile(f.read(), "map_objects.py", "exec"), scope)
    return scope["PAYLOAD_ROUTES"], scope["CAPTURE_POINTS"]


def static_cameras():
    """{map: [(x, y, z, lx, ly, lz, same_way), ...]} - the game's own fixed cameras, most used first: where each
    stands, where it looks (the view its makers gave it) and how much it keeps to that (1 = always, towards 0 = it
    turns with the players). From build_static_cameras.py."""
    try:
        with open(os.path.join(HERE, "static_cameras.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        print("no static_cameras.json - run build_static_cameras.py first (the director then has no fixed cameras)")
        return {}
    return {m: [tuple(c["pos"]) + tuple(c.get("looks", (0.0, 0.0, 1.0))) + (c.get("same_way", 0.0),) for c in cams]
            for m, cams in data.items()}


def kept_grids():
    """The grids of the map_geometry.py that is there now (--keep-grids: only the fixed cameras are done again)."""
    import map_geometry
    return {name: {"lo": g["lo"], "shape": g["shape"], "check": g["check"], "bits": g["bits"]}
            for name, g in map_geometry.GRIDS.items()}


def main():
    grids = kept_grids() if "--keep-grids" in sys.argv else {MAPS[m]: build(m) for m in MAPS}
    routes, points = objects()
    statics = static_cameras()
    out = ['"""Generated by build_map_geometry.py - do not edit. Wall grids of the four combat maps (from the 3D replay',
           "viewer's map models, github.com/vibinator/EchoCombat-Replay-Stats), the game's own fixed spectator cameras",
           '(from old replays), payload routes and capture points."""',
           "import base64", "import zlib", "",
           f"CELL = {CELL}",
           "PAYLOAD_ROUTES = " + repr({MAPS[k]: v for k, v in routes.items()}),
           "CAPTURE_POINTS = " + repr({MAPS[k]: v for k, v in points.items()}),
           "STATIC_CAMERAS = " + repr(statics),
           "GRIDS = {"]
    for name, g in grids.items():
        out.append(f'    "{name}": {{"lo": {g["lo"]}, "shape": {g["shape"]}, "check": {g["check"]},')
        out.append('        "bits": (')
        out += [f'            "{g["bits"][i:i + 100]}"' for i in range(0, len(g["bits"]), 100)]
        out.append("        )},")
    out += ["}", "", "_cache = {}", "", "",
            "def grid(map_name):",
            '    """(lo, shape, wall bits) of a map, or None when there is none. Unpacked once. A bit is cell',
            "    (ix, iy, iz) at index (ix * shape[1] + iy) * shape[2] + iz, most significant bit first; set = the cell",
            '    holds a surface of the map model."""',
            "    if map_name not in _cache:",
            "        g = GRIDS.get(map_name)",
            '        _cache[map_name] = (g["lo"], g["shape"], zlib.decompress(base64.b64decode(g["bits"]))) if g else None',
            "    return _cache[map_name]", ""]
    target = os.path.join(HERE, "map_geometry.py")
    with open(target, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out))
    print(f"wrote {target} ({os.path.getsize(target) / 1024:.0f} KB), fixed cameras: "
          + ", ".join(f"{m} {len(c)}" for m, c in statics.items()))


if __name__ == "__main__":
    main()
