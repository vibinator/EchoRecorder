"""Checks of the camera code in APICapture.py and camera_director.py.   python camera_test.py [--quick]

No game is needed and nothing is sent anywhere: frames (saved replays, or made up here) are fed through the
recorder's own camera tick, and the sender (CameraLink) is stepped by hand - what it would send is recorded and
"answered" as the game does. --quick leaves out the four whole replays (about 3 minutes).

What a whole replay cannot show is the picture itself and the timing of a real game's frames: those are looked at
live (see README, "Camera").
"""
import glob
import json
import math
import os
import random
import sys
import zipfile
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    import APICapture as A  # noqa: E402  (in the recorder)
    # These checks must not add lines to a recorder log: a log left next to these scripts is taken for the
    # recorder's own by its other tools (decode_events.py, e2e_test.py) and hides the real one.
    A.LOG_FILE = None
except ImportError:
    import spectator_camera as A  # noqa: E402  (in the standalone project: the same camera code, see its README)

D = A.camera_director
G = D.map_geometry if D is not None else None
MAPS = {"dyson": "mpl_combat_dyson", "combustion": "mpl_combat_combustion", "fission": "mpl_combat_fission",
        "surge": "mpl_combat_gauss"}
ok = True
failed = []


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    if not cond:
        failed.append(name)
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


def forward_of(p):
    return (2 * (p["qx"] * p["qz"] + p["qw"] * p["qy"]), 2 * (p["qy"] * p["qz"] - p["qw"] * p["qx"]),
            1 - 2 * (p["qx"] ** 2 + p["qy"] ** 2))


def rotate(q, v):
    x, y, z, w = q
    cx, cy, cz = y * v[2] - z * v[1], z * v[0] - x * v[2], x * v[1] - y * v[0]
    dx, dy, dz = y * cz - z * cy, z * cx - x * cz, x * cy - y * cx
    return (v[0] + 2 * (w * cx + dx), v[1] + 2 * (w * cy + dy), v[2] + 2 * (w * cz + dz))


def angle(a, b):
    """Degrees between two directions - by their cross product, which is exact for small angles and for vectors
    not quite of length 1 (the arc cosine of two nearly equal directions rounded to 5 places is out by 0.1-0.3
    degrees: over a 6 ms step that read as 90 deg/s)."""
    cx, cy, cz = a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]
    return math.degrees(math.atan2(math.sqrt(cx * cx + cy * cy + cz * cz), sum(x * y for x, y in zip(a, b))))


class FakeSlot:
    tag = "[test]"
    index = 0
    port = 1

    def __init__(self):
        self.posts = []
        self.logs = []
        # the camera fields of APICapture.Slot
        self.cam = None
        self.camTaken = self.camOff = self.camSeen = False
        self.camOffSince = None
        self.camAskAt = 0.0
        self.director = None
        self.roomSince = self.roomGone = self.waitSince = self.noPoseSince = None
        self.roomLeftAt = self.warLogAt = self.followAt = self.uiAskAt = self.followSince = 0.0
        self.followNum = -1
        self.followAstray = 0
        self.uiHidden = self.followPlay = False
        self.matchPlayers = 0

    def log(self, m):
        self.logs.append(m)


class T:
    frames = 0


A.CameraLink.start = lambda self: None  # no thread: the sender is stepped here
errors = []
A.log_error = lambda msg: errors.append(msg)


class JsonShim:
    """Stands in for the json module inside APICapture, so that a replay frame that was parsed (and changed) here
    is not parsed a second time by the camera tick."""
    frame = None

    def loads(self, text):
        frame, self.frame = self.frame, None
        return frame if frame is not None else json.loads(text)

    def __getattr__(self, name):
        return getattr(json, name)


shim = A.json = JsonShim()


def step(slot, now, where=None):
    """What the sender thread does in one round: the next request, sent and answered at once. Each request is
    kept as (path, payload, time, where the players were, camera id, the time of the game's frame it is for)."""
    link = slot.cam
    if link is None:
        return
    for _ in range(4):
        what = link.next(now)
        if what is None:
            break
        slot.posts.append((what[0], dict(what[1]), now, where, link.cut, link.forFrame))
        link.answered(what, True, now)
        if what[0] == "/camera_transform":
            break


def player(name, uid, pos, look=(0.0, 0.0, 1.0), vel=(0.0, 0.0, 0.0), deaths=0, kills=0, damage=0.0, loaded=True):
    """A player of a made-up frame. Its hands are where a player's are, beside and below the head - not loaded:
    as the game lists a player that has not loaded in yet, everything at exactly 0, 0, 0. (Only such a player is at
    exactly 0, 0, 0 in the game: a made-up one that is put there is moved a hair off it.)"""
    if not loaded:
        pos, look, vel = (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, 0.0)
    elif not any(pos):
        pos = (0.0, 1e-4, 0.0)
    part = {"position": list(pos), "forward": list(look), "left": [1.0, 0.0, 0.0], "up": [0.0, 1.0, 0.0]}
    at = list(pos) if not loaded else [pos[0] + 0.25, pos[1] - 0.35, pos[2] + 0.3]
    hand = {"pos": at, "forward": list(look), "left": [1.0, 0.0, 0.0], "up": [0.0, 1.0, 0.0]}
    return {"name": name, "userid": uid, "playerid": uid, "head": part, "body": part, "lhand": hand, "rhand": hand,
            "velocity": list(vel), "Arm": "Right", "stats": {"deaths": deaths, "kills": kills, "damage": damage}}


def frame_of(blue, orange, mapname="mpl_made_up", kill=None):  # (a map without walls or fixed cameras)
    return {"map_name": mapname, "last_kill": kill or {"killer": "", "killed": "", "killed_with": ""},
            "player": {"vr_position": [0.0, 0.0, 0.0], "vr_forward": [0.0, 0.0, 1.0]},
            "teams": [{"team": "BLUE TEAM", "players": blue}, {"team": "ORANGE TEAM", "players": orange}]}


# ---- the modules and the numbers they are built on ----------------------------------------------------------

check("camera_director and map_geometry loaded", D is not None and G is not None)
check("wall grids for all four maps",
      all(G.grid(m) and len(G.grid(m)[2]) * 8 >= G.grid(m)[1][0] * G.grid(m)[1][1] * G.grid(m)[1][2] for m in MAPS.values()))
check("the game's fixed cameras for all four maps, each with where it looks",
      all(len(G.STATIC_CAMERAS.get(m, ())) >= 10 and all(len(c) == 7 and abs(math.hypot(*c[3:6]) - 1) < 0.01
                                                        for c in G.STATIC_CAMERAS[m]) for m in MAPS.values()),
      str({m: len(G.STATIC_CAMERAS.get(m, ())) for m in MAPS.values()}))

# quaternions the live test sent and the game read back as the right forward vector
for pos, tgt, want in (((187.7, -10.5, 33.0), (187.5, -11.5, 48.0), (0.033274249529521495, -0.006662530747527955, 0.00022181847203616117, 0.9994240270269926)),
                       ((187.7, -10.5, 46.0), (187.7, -12.0, 34.0), (0.0, 0.9980676020975903, -0.06213744155632879, 0.0)),
                       ((180.5, -10.0, 37.0), (192.0, -12.0, 38.0), (0.06314941041122665, 0.6733002242588981, -0.0578964578406705, 0.7343888344379532)),
                       ((178.4, -11.5, 38.0), (187.0, -11.5, 47.0), (0.0, 0.3721621345911496, 0.0, 0.9281677356903542))):
    for fn in (A.look_quat, D.look_quat):
        got = fn(pos, tgt)
        same = all(abs(a - b) < 1e-9 for a, b in zip(got, want)) or all(abs(a + b) < 1e-9 for a, b in zip(got, want))
        check(f"{fn.__module__}.look_quat {pos}->{tgt} is what the game read back as the right direction", same, str(got))
# any direction: the quaternion looks the way asked, is of length 1, and the camera is level and the right way up
random.seed(7)
worst = [0.0, 0.0, 0.0]
upside = 0
for _ in range(5000):
    f = D._unit((random.uniform(-1, 1), random.uniform(-1, 1), random.uniform(-1, 1)))
    if abs(f[1]) > 0.995:
        continue
    pos = (random.uniform(-50, 50), random.uniform(-10, 10), random.uniform(-50, 50))
    for fn in (A.look_quat, D.look_quat):
        quat = fn(pos, tuple(pos[i] + f[i] * 7 for i in range(3)))
        worst[0] = max(worst[0], angle(rotate(quat, (0.0, 0.0, 1.0)), f), angle(forward_of(dict(zip(("qx", "qy", "qz", "qw"), quat))), f))
        worst[1] = max(worst[1], abs(rotate(quat, (1.0, 0.0, 0.0))[1]))
        worst[2] = max(worst[2], abs(math.sqrt(sum(c * c for c in quat)) - 1))
        upside += rotate(quat, (0.0, 1.0, 0.0))[1] < 0
check(f"look_quat in 5000 random directions: looks the way asked ({worst[0]:.4f} deg off at most), level, the right way up",
      worst[0] < 0.01 and worst[1] < 1e-6 and worst[2] < 1e-6 and not upside, str((worst, upside)))
# straight up / down: the picture must not spin (left is kept), and the camera never looks that steeply anyway
for fn in (A.level_left, D.level_left):
    spin = []
    left = None
    for k in range(60):
        f = D._unit((0.02 * math.cos(k / 3), 1.0, 0.02 * math.sin(k / 3)))  # wobbling about straight up
        new = fn(f, left)
        if left is not None:
            spin.append(angle((new[0], 0.0, new[2]), (left[0], 0.0, left[2])))
        left = new
    check(f"{fn.__module__}.level_left: looking straight up, the camera's left hardly moves (largest change {max(spin):.2f} deg; "
          f"worked out anew each time it would swing round)", max(spin) < 1.0)
steep = [A.no_steeper(D._unit((random.uniform(-1, 1), random.choice((-1, 1)) * random.uniform(8, 50), random.uniform(-1, 1))))
         for _ in range(500)]  # (all of these are steeper than 80 degrees)
check(f"the camera never looks steeper than {A.CAMERA_MAX_PITCH:.0f} degrees up or down, and keeps its heading",
      all(abs(abs(math.degrees(math.asin(w[1]))) - A.CAMERA_MAX_PITCH) < 0.01 and abs(D._len(w) - 1) < 1e-9 for w in steep)
      and A.no_steeper((0.6, 0.0, 0.8)) == (0.6, 0.0, 0.8))


# ---- the trail: gaps, smoothing ----------------------------------------------------------------------------

trail = D.Trail()
for k in range(100):
    trail.add((k * 0.2, 0.0, 0.0), 1 / 30)             # 20 m straight
trail.add((19.8 + 3.0, 0.0, 4.0), 1 / 30)              # moved 5 m in one frame: a gap
for k in range(1, 60):
    trail.add((22.8 + k * 0.2, 0.0, 4.0), 1 / 30)      # and on
check("a move too far for flying is a gap in the trail: it adds no length",
      len(trail.gaps) == 1 and abs(trail.cum[-1] - (19.8 + D.GAP_LEN + 11.8)) < 1e-6, str((trail.gaps, trail.cum[-1])))
between = [trail.smooth(trail.gaps[0] - 2.0 + k * 0.05)[0] for k in range(81)]
check("no place on the trail lies between the two ends of a gap",
      all(p[0] <= 19.8 + 1e-6 and abs(p[2]) < 1e-6 or p[0] >= 22.8 - 1e-6 and abs(p[2] - 4.0) < 1e-6 for p in between),
      str([p for p in between if not (p[0] <= 19.8 + 1e-6 or p[0] >= 22.8 - 1e-6)][:3]))
far = D.Trail()
far.add((0.0, 0.0, 0.0))
far.add((0.5, 0.0, 0.0), 1 / 30)
gen = far.gen
far.add((30.0, 0.0, 0.0), 1 / 30)
check("a move of more than TRAIL_JUMP starts the trail again", far.gen == gen + 1 and len(far.pts) == 1)
lag = D.Trail()
for k in range(40):
    lag.add((0.0, 0.0, k * 0.2), 1 / 30, (0.0, 0.0, 6.0))
lag.add((0.0, 0.0, 7.8 + 3.5), 1 / 30, (0.0, 0.0, 0.0))  # jumps 3.5 m ahead along its flight; the game gives no velocity then
for k in range(1, 20):
    lag.add((0.0, 0.0, 11.3 + k * 0.2), 1 / 30, (0.0, 0.0, 6.0))
side = D.Trail()
for k in range(40):
    side.add((0.0, 0.0, k * 0.2), 1 / 30, (0.0, 0.0, 6.0))
side.add((3.5, 0.0, 7.8), 1 / 30, (0.0, 0.0, 6.0))       # put 3.5 m to the side
check("a jump ahead along the player's own flight (a game that cannot keep up) is path, a jump to the side is a gap",
      not lag.gaps and abs(lag.cum[-1] - (7.8 + 3.5 + 3.8)) < 1e-6 and len(side.gaps) == 1, str((lag.gaps, lag.cum[-1], side.gaps)))

# last_kill gives players by name, or as "playerid:N" (the low 16 bits are the player's playerid in /session)
ps = D.players_of({"teams": [{"players": [{"name": "Ann", "userid": 11, "playerid": 5, "head": {"position": [0, 0, 0]}}]},
                             {"players": [{"name": "Bob", "userid": 12, "playerid": 0, "head": {"position": [1, 0, 0]}}]}]})
check("last_kill's players are found by name and by 'playerid:N'",
      D.named(ps, "Ann").uid == "11" and D.named(ps, "playerid:65541").uid == "11" and D.named(ps, "playerid:262144").uid == "12"
      and D.named(ps, "playerid:65543") is None and D.named(ps, "") is None and D.named(ps, "Nobody") is None)
wob = D.Trail()
for k in range(300):  # a head that wobbles 8 cm about a straight flight
    wob.add((k * 0.1, 0.08 * math.sin(k * 0.9), 0.08 * math.cos(k * 1.3)), 1 / 30)
raw = max(abs(wob.at(10.0 + k * 0.05)[1]) for k in range(200))
smooth = max(abs(wob.smooth(10.0 + k * 0.05)[0][1]) for k in range(200))
check(f"the camera's place leaves out the head's small movements (a wobble of {100 * raw:.0f} cm in the trail is {100 * smooth:.1f} cm in it)",
      smooth < raw * 0.45, str((raw, smooth)))


# ---- the director on made-up frames ------------------------------------------------------------------------

def fly(director, seconds, blue_at, orange_at, t0=1000.0, deaths=None, kill=None, look=None):
    """Feed `seconds` of frames (30 a second): blue_at(t) and orange_at(t) give the positions of one player each
    plus a second pair that stands still out of the way. Returns the poses."""
    poses = []
    for k in range(int(seconds * 30)):
        t = k / 30
        b, o = blue_at(t), orange_at(t)
        d = deaths(t) if deaths else (0, 0)
        fr = frame_of([player("b1", 1, b, look=look(t) if look else D._unit(D._sub(o, b)), deaths=d[0]),
                       player("b2", 2, (40.0, 0.0, 40.0))],
                      [player("o1", 3, o, look=D._unit(D._sub(b, o)), deaths=d[1]), player("o2", 4, (-40.0, 0.0, 40.0))],
                      kill=kill(t) if kill else None)
        director.tick(fr, t0 + t)
        poses.append((t, director.pose, director.view, director.camId))
    return poses


# A player flying steadily away is followed steadily; one that stops is left standing in the picture.
d = D.Director()
poses = fly(d, 20.0, lambda t: (0.0, 0.0, min(t, 12.0) * 4.0), lambda t: (3.0, 0.0, min(t, 12.0) * 4.0 + 8.0))
views = {p[2] for p in poses if p[2]}
mine = [p for p in poses if p[1] is not None and p[2] is not None and p[2][0] == "trail"]
check("made-up flight: the director shows a trail view", len(mine) > 400, str((len(mine), views)))
if mine:
    uid = mine[-1][2][1]
    who = (lambda t: (0.0, 0.0, min(t, 12.0) * 4.0)) if uid == "1" else (lambda t: (3.0, 0.0, min(t, 12.0) * 4.0 + 8.0))
    gaps = [D._dist(p[1][0], who(p[0])) for p in mine if p[2][1] == uid and 5.0 < p[0] < 11.5]
    check(f"a player flying steadily at 4 m/s is followed at a steady distance ({min(gaps):.2f} .. {max(gaps):.2f} m)",
          gaps and max(gaps) - min(gaps) < 0.6 and max(gaps) <= D.LEASH[0] + 1.0, str((min(gaps), max(gaps))) if gaps else "no samples")
    speeds = [D._len(p[1][1]) for p in mine if p[2][1] == uid and p[0] > 15.0]
    check(f"once the player has stopped the camera stands still (it moves {max(speeds):.3f} m/s at most)",
          speeds and max(speeds) < 0.05, str(max(speeds)) if speeds else "no samples")
    steps = [D._dist(a[1][0], b[1][0]) for a, b in zip(mine, mine[1:]) if a[3] == b[3]]
    check(f"the camera's place never jumps within one camera (largest step {max(steps):.2f} m in a frame)", max(steps) < 0.8)

# A death that only the player's own count shows (last_kill does not name it) ends the view of it.
d = D.Director()
poses = fly(d, 12.0, lambda t: (0.0, 0.0, min(t, 5.0) * 3.0), lambda t: (2.0, 0.0, min(t, 5.0) * 3.0 + 30.0),
            deaths=lambda t: (1 if t > 7.0 else 0, 0))
before = [p[2] for p in poses if 6.0 < p[0] < 7.0]
after = [p[2] for p in poses if p[0] > 7.0 + D.DEATH_HOLD + 0.3]
check("a death shown only by the player's own count ends the view of that player after DEATH_HOLD",
      "1" in d.dead and before and all(v == ("trail", "1") for v in before) and all(v != ("trail", "1") for v in after),
      str((before[-1] if before else None, after[:1])))
held = [p[2] for p in poses if 7.1 < p[0] < 7.0 + D.DEATH_HOLD - 0.2]
check("... and until then the camera stays on the fallen player", held and all(v == ("trail", "1") for v in held), str(held[:2]))

# A player right next to the camera's place makes the camera back away, never sit inside it.
d = D.Director()
poses = fly(d, 16.0, lambda t: (0.0, 0.0, 12.0 - abs(12.0 - min(t, 6.0) * 4.0) if t < 6.0 else 0.0),  # out 12 m and back
            lambda t: (60.0, 0.0, 60.0))
near = [D._dist(p[1][0], (0.0, 0.0, 0.0)) for p in poses if p[1] is not None and p[2] == ("trail", "1") and p[0] > 9.0]
check(f"a player that comes back to where it started does not end up inside the camera (nearest {min(near) if near else 0:.2f} m)",
      near and min(near) >= D.LEASH_NEAR * 0.7, str(min(near)) if near else "no samples")


# ---- behind its player: the camera in space players have been in (map_free) ------------------------------------
# (The owner's marks on a live match, 2026-11-13: "it shouldn't be facing the player, it should be behind them",
# "this appears to be out of bounds". The made-up maps above have no free space: there the camera is on the trail.)

F = D.map_free
check("map_free loaded: free space for all four maps, every cube a camera may stand in is one a line may pass",
      F is not None and all(F.grid(m) is not None and len(F.grid(m)[2]) * 8 >= F.grid(m)[1][0] * F.grid(m)[1][1] * F.grid(m)[1][2]
                            and len(F.grid(m)[2]) == len(F.grid(m)[3])
                            and int.from_bytes(F.grid(m)[3], "little") & ~int.from_bytes(F.grid(m)[2], "little") == 0
                            and F.GRIDS[m]["sure_cubes"] > 100000 for m in MAPS.values()),
      str({m: F.GRIDS[m]["sure_cubes"] for m in MAPS.values()}) if F is not None else "no map_free")
check("the capture point of Dyson and Combustion is free space, a place 300 m out is not",
      all(D.FreeSpace.of(m).known(G.CAPTURE_POINTS[m]) for m in G.CAPTURE_POINTS)
      and not D.FreeSpace.of("mpl_combat_dyson").known((300.0, 0.0, 0.0)) and D.FreeSpace.of("mpl_made_up") is None)
g = (0.0, 0.0, 1.0)
for k in range(200):
    g = D.turned(g, (0.0, 0.0, -1.0), 1.0 - math.exp(-(1 / 30) / D.FACE_TAU))
check("the way a player faces follows a head that has turned right round (a mix of the two ways would stay where it was)",
      angle(g, (0.0, 0.0, -1.0)) < 1.0 and abs(D._len(g) - 1) < 1e-9
      and angle(D.turned((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), 0.5), D._unit((1.0, 0.0, 1.0))) < 0.01, str(g))


def made_free(name, lo=(-80.0, -20.0, -80.0), hi=(80.0, 20.0, 80.0), holes=(), only=None):
    """A made-up map of free space: every cube from lo to hi, except those in a hole ((x0, y0, z0), (x1, y1, z1)) -
    or, with `only`, just the cubes in those boxes."""
    cell = F.VOXEL
    low = tuple(int(v // cell) for v in lo)
    shape = tuple(int(hi[i] // cell) - low[i] for i in range(3))
    size = (shape[0] * shape[1] * shape[2] + 7) // 8
    bits = bytearray(size) if only else bytearray(b"\xff" * size)
    for box in (only or holes):
        a = [max(0, int(box[0][i] // cell) - low[i]) for i in range(3)]
        b = [min(shape[i], int(box[1][i] // cell) - low[i]) for i in range(3)]
        for x in range(a[0], b[0]):
            for y in range(a[1], b[1]):
                for z in range(a[2], b[2]):
                    i = (x * shape[1] + y) * shape[2] + z
                    if only:
                        bits[i >> 3] |= 1 << (i & 7)
                    else:
                        bits[i >> 3] &= ~(1 << (i & 7)) & 0xFF
    F._cache[name] = (low, shape, bytes(bits), bytes(bits))
    return D.FreeSpace.of(name)


def chase(mapname, seconds, at, look, behind=True):
    """One player (uid 1) at at(t) facing look(t), another far off: (the director, a row for every frame in which
    the view is of player 1 - time, camera, player, the way it faces, which camera)."""
    d = D.Director()
    d.behind = behind
    rows = []
    for k in range(int(seconds * 30)):
        t = k / 30
        p = at(t)
        vel = tuple((at(t + 1 / 30)[i] - p[i]) * 30 for i in range(3))
        fr = frame_of([player("b1", 1, p, look=look(t), vel=vel)], [player("o1", 3, (30.0, 0.0, 30.0), look=(0.0, 0.0, -1.0))],
                      mapname=mapname)
        d.tick(fr, 1000.0 + t)
        if d.pose is not None and d.view == ("trail", "1"):
            rows.append((t, d.pose[0], p, look(t), d.camId))
    return d, rows


def share_behind(rows):
    return sum(1 for r in rows if D._cos(r[3], D._sub(r[2], r[1])) > 0.5) / max(1, len(rows))


AHEAD = (0.0, 0.0, 1.0)
free = made_free("mpl_free_all")
d, rows = chase("mpl_free_all", 20.0, lambda t: (0.0, 0.0, min(t, 12.0) * 4.0), lambda t: AHEAD)
late = [r for r in rows if r[0] > 3.0]
dists = [D._dist(r[1], r[2]) for r in late]
check(f"free space all round: the camera is behind a player flying ahead ({100 * share_behind(late):.0f}% of the time, "
      f"{min(dists):.1f}-{max(dists):.1f} m back) and never leaves the free space",
      len(late) > 400 and share_behind(late) > 0.98 and D.CHASE_NEAR <= min(dists) and max(dists) <= D.CHASE_LEASH + 1.0
      and all(free.known(r[1]) and free.clear(r[1], r[2]) for r in late) and d.counts["chase"] > 500 and d.counts["chase off"] == 0,
      str((len(late), share_behind(late), min(dists), max(dists), d.counts["chase"], d.counts["chase off"])))
steps = [D._dist(a[1], b[1]) * 30 for a, b in zip(late, late[1:]) if a[4] == b[4]]
still = [D._dist(a[1], b[1]) * 30 for a, b in zip(late, late[1:]) if a[0] > 15.0]
check(f"... it flies no faster than its player needs (fastest {max(steps):.1f} m/s for a player at 4 m/s), without a cut, and "
      f"stands once the player has stopped", max(steps) < 6.0 and len({r[4] for r in late}) == 1 and still and max(still) < 0.05,
      str((max(steps), len({r[4] for r in late}), max(still) if still else None)))
check("... and the log's own count says so (behind its player on nearly every tick on a player)",
      d.counts["on a player"] >= len(rows) and d.counts["behind"] > 0.95 * d.counts["on a player"],
      str((d.counts["on a player"], d.counts["behind"], len(rows))))
d, rows = chase("mpl_free_all", 20.0, lambda t: (0.0, 0.0, min(t, 6.0) * 4.0), lambda t: AHEAD if t < 8.0 else (0.0, 0.0, -1.0))
late = [r for r in rows if r[0] > 11.0]
check(f"a player that turns right round has the camera behind it again within 3 s (from then on {100 * share_behind(late):.0f}% of the time)",
      len(late) > 200 and share_behind(late) > 0.98, str((len(late), share_behind(late))))
d, rows = chase("mpl_free_all", 24.0, lambda t: (0.0, 0.0, t * 1.5),
                lambda t: (math.sin(math.radians(35) * math.sin(t * 4.2)), 0.0, math.cos(math.radians(35) * math.sin(t * 4.2))))
late = [r for r in rows if r[0] > 3.0]
side = [abs(r[1][0]) for r in late]
check(f"a head looking about (35 degrees either way) does not swing the camera about: it keeps within {max(side):.2f} m of "
      f"straight behind, without a cut", late and max(side) < 1.0 and len({r[4] for r in late}) == 1, str(max(side)) if side else "no view")
# a player with its back to space nobody has been in: no place behind it - beside it then, never in that space
free = made_free("mpl_free_wall", holes=[((-80.0, -20.0, -80.0), (80.0, 20.0, 10.0))])
d, rows = chase("mpl_free_wall", 16.0, lambda t: (min(t, 4.0) * 3.0 - 12.0, 0.0, 11.0), lambda t: AHEAD)
late = [r for r in rows if r[0] > 3.0]
front = sum(1 for r in late if D._cos(r[3], D._sub(r[2], r[1])) < -0.3)
check(f"a player with unknown space 1 m behind it: the camera is never in that space and never in front of the player "
      f"({len(late)} frames, in front in {front})",
      len(late) > 300 and all(free.known(r[1]) for r in late) and front == 0 and d.counts["chase"] > 300,
      str((len(late), sum(1 for r in late if not free.known(r[1])), front, d.counts["chase"])))
# a corridor 2 m wide with a corner: the camera stays in it
free = made_free("mpl_free_corridor", only=[((-1.0, -1.0, -5.0), (1.0, 1.0, 31.0)), ((-1.0, -1.0, 29.0), (40.0, 1.0, 31.0))])
d, rows = chase("mpl_free_corridor", 24.0,
                lambda t: (0.0, 0.0, min(t * 4.0, 30.0)) if t < 9.0 else (min((t - 9.0) * 4.0, 30.0), 0.0, 30.0),
                lambda t: AHEAD if t < 7.5 else (1.0, 0.0, 0.0))
late = [r for r in rows if r[0] > 3.0]
out = sum(1 for r in late if not free.known(r[1]))
check(f"a corridor with a corner: the camera never leaves the corridor ({out} of {len(late)} frames outside it) and is behind "
      f"its player {100 * share_behind(late):.0f}% of the time", len(late) > 500 and out == 0 and share_behind(late) > 0.8,
      str((len(late), out, share_behind(late))))
# no free space known, or the part switched off: the camera on the trail, exactly as without the map
made_free("mpl_free_none", only=[((60.0, 0.0, 60.0), (61.0, 1.0, 61.0))])
flown = (lambda t: (0.0, 0.0, min(t, 10.0) * 4.0), lambda t: AHEAD)
d0, plain = chase("mpl_made_up", 14.0, *flown)
d1, none = chase("mpl_free_none", 14.0, *flown)
d2, off = chase("mpl_free_all", 14.0, *flown, behind=False)
check("where no free space is known near the player the camera is on the player's trail, exactly as on a map without any",
      len(plain) > 300 and [r[1] for r in none] == [r[1] for r in plain] and d1.counts["chase"] == 0,
      str((len(plain), len(none), d1.counts["chase"])))
check('"Stay behind the player" switched off: the camera on the trail, exactly as before there was a map of free space',
      [r[1] for r in off] == [r[1] for r in plain] and d2.counts["chase"] == 0 and d2.counts["chase off"] == 0,
      str((len(off), d2.counts["chase"])))
A.CAMERA, keep_behind = "director", A.CAMERA_BEHIND
for want in (False, True):
    A.CAMERA_BEHIND = want
    slot, t = FakeSlot(), T()
    t.frames = 99999
    for k in range(60):
        fr = frame_of([player("b1", 1, (0.0, 0.0, k * 0.1))], [player("o1", 3, (5.0, 0.0, 0.0))])
        A.room_camera_tick(slot, t, json.dumps(fr).encode(), 6000.0 + k / 30)
        step(slot, 6000.0 + k / 30, "play")
    check(f"the recorder's switch (settings key camera_behind = {str(want).lower()}) is the director's",
          ("camera_behind", "CAMERA_BEHIND") in A.CAMERA_PARTS and slot.director not in (None, False) and slot.director.behind is want,
          str(getattr(slot.director, "behind", None)))
A.CAMERA_BEHIND = keep_behind

# As much of the fight in the picture as can be ("group fights are good, ie more deaths/shooting in one frame is
# good"): a player flying slowly ahead at an enemy 12 m in front of it, a second enemy 12 m off to its right aiming
# at it too.


def in_pic(pose, pos):
    way = D._unit(D._sub(pose[2], pose[0]))
    left, up = D.frame_of(way)
    return D.in_picture(D._sub(pos, pose[0]), way, left, up, math.tan(pose[4] / 2))


def fight(seconds, behind=True, side=12.0):
    """(the director, per frame after 3 s: its pose, where the three players are)"""
    d = D.Director()
    d.behind = behind
    rows = []
    for k in range(int(seconds * 30)):
        t = k / 30
        b = (0.0, 0.0, t * 0.8)
        o1, o2 = (0.5, 0.0, b[2] + 12.0), (side, 0.5, b[2] + 4.0)
        fr = frame_of([player("b1", 1, b, look=D._unit(D._sub(o1, b)), vel=(0.0, 0.0, 0.8))],
                      [player("o1", 3, o1, look=D._unit(D._sub(b, o1)), vel=(0.0, 0.0, 0.8)),
                       player("o2", 4, o2, look=D._unit(D._sub(b, o2)), vel=(0.0, 0.0, 0.8))], mapname="mpl_free_all")
        d.tick(fr, 1000.0 + t)
        if d.pose is not None and t > 3.0:
            rows.append((d.pose, (b, o1, o2)))
    return d, rows


keep_group = (D.GROUP_GAIN, D.GROUP_AIM, D.CHASE_SPOT)
d, rows = fight(15.0)
held = sum(all(in_pic(pose, p) for p in ps) for pose, ps in rows) / max(1, len(rows))
D.GROUP_AIM = 0.0
d0, rows0 = fight(15.0)
held0 = sum(all(in_pic(pose, p) for p in ps) for pose, ps in rows0) / max(1, len(rows0))
check(f"a fight of three: the camera aims towards the middle of the fighting and has all three in the picture {100 * held:.0f}% "
      f"of the time (aiming only at what its player aims at: {100 * held0:.0f}%)", len(rows) > 300 and held > 0.95 and held0 < 0.2,
      str((len(rows), held, held0)))
D.GROUP_AIM = keep_group[1]
subject = next(p for p in d.live if p.uid == d.subject)
others = [p for p in d.live if p.uid != d.subject]
behind_it = tuple(subject.pos[i] - 4.5 * d.face[subject.uid][i] for i in range(3))
before_it = tuple(subject.pos[i] + 4.5 * d.face[subject.uid][i] for i in range(3))
with_them, without = d.company(behind_it, subject), d.company(before_it, subject)
D.GROUP_GAIN = keep_group[0] * 2
check(f"a place from which the other fighters are in the picture is worth more ({with_them:.2f}) than one from which they are "
      f"not ({without:.2f}), in step with GROUP_GAIN", len(others) == 2 and with_them > 0.3 and without == 0.0
      and abs(d.company(behind_it, subject) - min(2 * with_them, D.GROUP_GAIN * D.GROUP_CAP)) < 1e-9, str((with_them, without)))
D.GROUP_GAIN = keep_group[0]
d1, off = fight(10.0, behind=False)
D.GROUP_GAIN, D.GROUP_AIM, D.CHASE_SPOT = 0.0, 0.0, 0
d2, plain = fight(10.0, behind=False)
D.GROUP_GAIN, D.GROUP_AIM, D.CHASE_SPOT = keep_group
check('"Stay behind the player" switched off switches all of that off with it: the same camera, frame for frame',
      len(off) > 150 and [r[0][:5] for r in off] == [r[0][:5] for r in plain], str((len(off), len(plain))))

# Round its player no faster than it can turn ("it wasn't aimed at the action, and camera paned straight into an
# object": live, its player turned and the camera flew 7 m round it in a second - nobody was in the picture).
# A player that stops and turns a quarter round: the camera goes round behind it, the line to its player swinging
# no faster than CHASE_TURN.
d, rows = chase("mpl_free_all", 20.0, lambda t: (0.0, 0.0, min(t, 6.0) * 4.0), lambda t: AHEAD if t < 8.0 else (1.0, 0.0, 0.0))
swing = []
for a, b in zip(rows, rows[1:]):
    if a[4] == b[4] and a[0] > 7.0:
        swing.append(angle(D._sub(a[2], a[1]), D._sub(b[2], b[1])) * 30)
late = [r for r in rows if r[0] > 16.0]
check(f"a player that stops and turns a quarter round: the camera goes round behind it ({100 * share_behind(late):.0f}% of the time from "
      f"8 s after), the line to its player swinging {max(swing):.0f} deg/s at most (CHASE_TURN {D.CHASE_TURN:.0f})",
      late and share_behind(late) > 0.95 and swing and max(swing) <= D.CHASE_TURN * 1.15, str((share_behind(late), max(swing) if swing else None)))
d, rows = chase("mpl_free_all", 20.0, lambda t: (0.0, 0.0, min(t, 6.0) * 4.0), lambda t: AHEAD if t < 8.0 else (0.0, 0.0, -1.0))
swing = [angle(D._sub(a[2], a[1]), D._sub(b[2], b[1])) * 30 for a, b in zip(rows, rows[1:]) if a[4] == b[4] and a[0] > 7.0]
late = [r for r in rows if r[0] > 16.0]
check(f"one that turns right round: the camera comes round behind it as its facing comes round ({100 * share_behind(late):.0f}% of the time from "
      f"8 s after), the line to its player never swinging faster than that either ({max(swing):.0f} deg/s at most)",
      late and share_behind(late) > 0.95 and max(swing) <= D.CHASE_TURN * 1.15, str((share_behind(late), max(swing))))
# a place straight across its player (further round than CHASE_SWING) is no place to fly to
keep_swing = D.CHASE_SWING
d = D.Director()
for k in range(30 * 8):
    d.tick(frame_of([player("b1", 1, (0.0, 0.0, min(k / 30, 6.0) * 4.0), look=AHEAD, vel=(0.0, 0.0, 4.0 if k < 180 else 0.0))],
                    [player("o1", 3, (30.0, 0.0, 30.0), look=(0.0, 0.0, -1.0))], mapname="mpl_free_all"), 1000.0 + k / 30)
cuts_before, at = d.counts["cut: behind its player"], d.pose[0]
d.face["1"] = (0.0, 0.0, -1.0)   # (its facing right round all at once: the place behind it is now straight across it)
for k in range(30 * 4):
    d.tick(frame_of([player("b1", 1, (0.0, 0.0, 24.0), look=(0.0, 0.0, -1.0))], [player("o1", 3, (30.0, 0.0, 30.0), look=(0.0, 0.0, -1.0))],
                    mapname="mpl_free_all"), 1008.0 + k / 30)
check(f"a place straight across its player (further round than CHASE_SWING {D.CHASE_SWING:.0f} degrees) is cut to, not flown to "
      f"({d.counts['cut: behind its player'] - cuts_before} cut)",
      d.view == ("trail", "1") and d.counts["cut: behind its player"] - cuts_before == 1 and D._dist(d.pose[0], at) > 5.0,
      str((d.view, d.counts["cut: behind its player"] - cuts_before, D._dist(d.pose[0], at))))


# ---- the war rooms: a camera of the recorder's own, standing still ----------------------------------------------
# ("it randomly went to the side": the owner, of three strips in a row of the game's follow view in a war room.)

def war_frame(t, blue_at, orange_at, mapname="mpl_free_all"):
    blue = [player("b%d" % i, 10 + i, pos) for i, pos in enumerate(blue_at(t))]
    orange = [player("o%d" % i, 20 + i, pos) for i, pos in enumerate(orange_at(t))]
    return frame_of(blue, orange, mapname=mapname)


def room_grid(mid, size=(30.0, 6.0, 30.0)):
    """A made-up war room: every cube of a box round `mid`."""
    cell = F.VOXEL
    low = tuple(int((mid[i] - size[i] / 2) // cell) for i in range(3))
    shape = tuple(int(size[i] // cell) for i in range(3))
    bits = bytes(b"\xff" * ((shape[0] * shape[1] * shape[2] + 7) // 8))
    return (low, shape, bits, bits)


ROOM_A, ROOM_B = (-150.0, -9.0, 200.0), (200.0, -9.0, -200.0)
F._cache[("rooms", "mpl_free_all")] = [room_grid(ROOM_A), room_grid(ROOM_B)]
blue_at = lambda t: [(ROOM_A[0] + 2.0 * math.sin(t * 0.7), ROOM_A[1], ROOM_A[2] + 1.5 * math.cos(t * 0.5)),  # noqa: E731
                     (ROOM_A[0] - 3.0, ROOM_A[1] + 0.3 * math.sin(t), ROOM_A[2] + 2.0),
                     (ROOM_A[0] + 3.0, ROOM_A[1], ROOM_A[2] - 2.5 + 0.5 * math.sin(t * 1.3))]
d = D.Director()
poses = []
for k in range(30 * 10):
    t = k / 30
    fr = war_frame(t, blue_at, lambda t: [])
    poses.append((t, d.war_room(fr, 3000.0 + t), [p["head"]["position"] for p in fr["teams"][0]["players"]]))
got = [p for p in poses if p[1] is not None]
places = {p[1][0] for p in got}
inside = sum(all(in_pic(p[1], pos) for pos in p[2]) for p in got) / max(1, len(got))
turn = max((angle(D._sub(a[1][2], a[1][0]), D._sub(b[1][2], b[1][0])) * 30 for a, b in zip(got, got[1:])), default=0.0)
check(f"three players moving about in a war room: the recorder's own camera has them all in the picture {100 * inside:.0f}% of the time "
      f"from {len(places)} place, standing still (it turns {turn:.1f} deg/s at most)",
      len(got) == len(poses) and len(places) == 1 and inside > 0.98 and turn < 10.0
      and all(D._dist(p[1][0], pos) >= D.WAR_OFF * 0.6 for p in got for pos in p[2]), str((len(got), len(places), inside, turn)))
check("... a place in the room that players have been in, and each new place is a new camera for the sender (a cut)",
      all(d.rooms.room_of(p[1][0]) is not None and d.rooms.room_of(p[1][0]).open_at(p[1][0]) for p in got) and got[0][1][5] == ("war", 1))
orange_at = lambda t: [(ROOM_B[0] + 1.0, ROOM_B[1], ROOM_B[2] + 2.0), (ROOM_B[0] - 2.0, ROOM_B[1], ROOM_B[2] - 1.0)]  # noqa: E731
d = D.Director()
rooms_shown = []
for k in range(30 * 40):
    t = k / 30
    pose = d.war_room(war_frame(t, blue_at, orange_at), 3100.0 + t)
    if pose is not None:
        near_a = D._dist(pose[0], ROOM_A) < 40.0
        if not rooms_shown or rooms_shown[-1][0] != near_a:
            rooms_shown.append([near_a, t, t])
        rooms_shown[-1][2] = t
stays = [b[2] - b[1] for b in rooms_shown[:-1]]
check(f"players in both war rooms: it shows one room, then the other, {D.WAR_HOLD:.0f} s each ({len(rooms_shown)} turns in 40 s: "
      f"{[round(s) for s in stays]} s)", len(rooms_shown) >= 3 and rooms_shown[0][0] and all(abs(s - D.WAR_HOLD) < 1.0 for s in stays), str(rooms_shown))
# a player of the other room missing from the frames for a moment (live, C4D82A15: the count of players went 3, 2, 3
# within two seconds, and the camera went to the other room and back - once for a tenth of a second)
d = D.Director()
switches, nones, was = [], 0, None
for k in range(30 * 40):
    t = k / 30
    gone_b = (5.0 <= t % 7.0 < 5.4)   # every 7 s the other room's players are not listed for 0.4 s
    pose = d.war_room(war_frame(t, blue_at, (lambda t: []) if gone_b else orange_at), 3150.0 + t)
    if pose is None:
        nones += 1
        continue
    near_a = D._dist(pose[0], ROOM_A) < 40.0
    if was is not None and near_a != was:
        switches.append(round(t, 1))
    was = near_a
gaps = [b - a for a, b in zip(switches, switches[1:])]
check(f"... and a room whose players are missing from the frames for 0.4 s does not end its turn early ({len(switches)} turns in 40 s "
      f"at {switches} s; no place {nones} frames)", nones == 0 and all(g >= D.WAR_HOLD - 0.5 for g in gaps) and len(switches) >= 2,
      str((switches, nones)))
d = D.Director()
check("a map whose war rooms are not known, or nobody in one: no camera of its own (the caller falls back on the follow view)",
      d.war_room(war_frame(0.0, blue_at, orange_at, mapname="mpl_made_up"), 3200.0) is None
      and d.war_room(war_frame(0.0, lambda t: [(0.0, 0.0, 5.0)], lambda t: []), 3201.0) is None)
A.CAMERA, keep_own = "director", A.CAMERA_WAR_OWN
for want in (True, False):
    A.CAMERA_WAR_OWN = want
    slot, t = FakeSlot(), T()
    t.frames = 99999
    for k in range(30 * 5):
        fr = war_frame(k / 30, blue_at, orange_at)
        A.room_camera_tick(slot, t, json.dumps(fr).encode(), 3300.0 + k / 30)
        step(slot, 3300.0 + k / 30)
    moves = [p for p in slot.posts if p[0] == "/camera_transform"]
    follows = [p for p in slot.posts if p[0] == "/camera_mode" and p[1].get("mode") == "follow"]
    if want:
        check(f"everybody in the war rooms: the recorder sends its own camera there ({len(moves)} updates in 5 s - it stands still - all in "
              f"a war room) and does not give the game's follow view the camera",
              len(moves) >= 3 and not follows and all(min(math.dist((m[1]["px"], m[1]["py"], m[1]["pz"]), r) for r in (ROOM_A, ROOM_B)) < 25.0
                                                      for m in moves), str((len(moves), len(follows))))
    else:
        check('... and with "Steady camera in the war rooms" switched off (settings key camera_war_own) it is the follow view, as before',
              ("camera_war_own", "CAMERA_WAR_OWN") in A.CAMERA_PARTS and follows and not moves, str((len(moves), len(follows))))
A.CAMERA_WAR_OWN = keep_own


# ---- the celebration room: the shots stay on while the players fly about in it ---------------------------------

A.CAMERA = "room"
slot, t = FakeSlot(), T()
t.frames = 99999
board = (188.0, -11.5, 40.0)
now = 5000.0
for k in range(30 * 16):
    now += 1 / 30
    sec = k / 30
    # two players in front of the board; after 7 s one flies up out of the box the players stand in
    b = (186.0, -12.0 + (max(0.0, sec - 7.0) * 2.5 if sec < 12 else 12.5), 38.0)
    fr = frame_of([player("b1", 1, b)], [player("o1", 3, (190.0, -12.0, 38.0))])
    A.room_camera_tick(slot, t, json.dumps(fr).encode(), now)
    step(slot, now, "room")
shots = [p[1]["fovy"] for p in slot.posts if p[0] == "/camera_transform"]
modes = [p[1].get("mode") for p in slot.posts if p[0] == "/camera_mode"]
check("a player flying out of the box in the celebration room does not end the room shots (live match E7F3D560)",
      slot.roomSince is not None and "follow" not in modes and 0.55 in shots and shots == sorted(shots, reverse=True),
      str((modes, shots[:4], slot.roomSince)))
for k in range(30 * 4):  # everybody has left the match: the scoreboard is still there
    now += 1 / 30
    A.room_camera_tick(slot, t, json.dumps(frame_of([], [])).encode(), now)
    step(slot, now, "room")
check("... nor does everybody leaving the match from the room",
      slot.roomSince is not None and "follow" not in [p[1].get("mode") for p in slot.posts if p[0] == "/camera_mode"])
for k in range(30 * 4):  # the game goes on into another match: players in the map
    now += 1 / 30
    fr = frame_of([player("b1", 1, (0.0, 0.0, k * 0.1))], [player("o1", 3, (5.0, 0.0, 0.0))])
    A.room_camera_tick(slot, t, json.dumps(fr).encode(), now)
    step(slot, now, "play")
tail = [p[:2] for p in slot.posts if p[0] in ("/camera_mode", "/ui_visibility")]
check("... but players back in a map do: the overlay comes back and the game's follow view takes over",
      slot.roomSince is None and ("/ui_visibility", {"enabled": True}) in tail and any(p[1].get("mode") == "follow" for p in tail),
      str(tail))


# ---- the parts that can be switched off one by one (the window's check list) ----------------------------------

def run_frames(seconds, where, start=7000.0):
    """Feed made-up frames (two players each side, all at `where(k, side)`) through the camera tick; the requests."""
    slot, t = FakeSlot(), T()
    t.frames = 99999
    for k in range(int(seconds * 30)):
        now = start + k / 30
        fr = frame_of([player("b1", 1, where(k, 0)), player("b2", 2, where(k, 1))],
                      [player("o1", 3, where(k, 2)), player("o2", 4, where(k, 3))])
        A.room_camera_tick(slot, t, json.dumps(fr).encode(), now)
        step(slot, now)
    return slot


A.CAMERA, A.CAMERA_ROOM, A.CAMERA_FIXED, A.CAMERA_WAR_ROOMS = "director", False, True, True
slot = run_frames(8.0, lambda k, i: (186.0 + i, -12.0, 38.0))
check("celebration room shots switched off: none are shown, the camera is with the players there (the game's follow view)",
      not any(p[0] == "/camera_transform" for p in slot.posts) and not any(p[0] == "/ui_visibility" for p in slot.posts)
      and any(p[0] == "/camera_mode" and p[1].get("mode") == "follow" for p in slot.posts), str([p[:2] for p in slot.posts[:4]]))
A.CAMERA_ROOM = True
slot = run_frames(4.0, lambda k, i: (186.0 + i, -12.0, 38.0))
check("... switched on: they are shown", any(p[0] == "/camera_transform" and p[1]["px"] > 150 for p in slot.posts)
      and any(p[:2] == ("/ui_visibility", {"enabled": False}) for p in slot.posts))
A.CAMERA_WAR_ROOMS = False
slot = run_frames(6.0, lambda k, i: ((-151.0, -10.0, 200.0 + i) if i < 2 else (200.0, -10.0, -199.0 + i)))
check("war rooms switched off: the camera is not given to the follow view while everybody waits there",
      not slot.posts, str([p[:2] for p in slot.posts[:4]]))
A.CAMERA_WAR_ROOMS = True
slot = run_frames(6.0, lambda k, i: ((-151.0, -10.0, 200.0 + i) if i < 2 else (200.0, -10.0, -199.0 + i)))
check("... switched on: it is", any(p[0] == "/camera_mode" and p[1].get("mode") == "follow" for p in slot.posts))

# A player that has not loaded in yet is listed at exactly 0, 0, 0 and is nowhere. (Live match A2A5A526, 2026-11-12:
# one for 24 s before the match, the other player in its war room - the camera stayed out of the war room, and for
# 4 s the game's follow view was given the player that was not there: a black picture.)
fr = frame_of([player("b1", 1, (203.4, -10.2, -199.0))], [player("o1", 3, (0.0, 0.0, 0.0), loaded=False)])
check("a player listed at 0, 0, 0 has not loaded in: with the others in a war room, everybody is in the war rooms",
      A.players_place(fr) == ("wait", 2) and [p.inmap for p in D.players_of(fr)] == [False, False],
      str((A.players_place(fr), [p.inmap for p in D.players_of(fr)])))
fr["teams"][1]["players"][0]["rhand"]["pos"] = [0.3, -0.5, -0.1]  # (as in its last frames before it appears)
check("... also in the frame or two in which its hands are already beside a head still at 0, 0, 0",
      A.players_place(fr) == ("wait", 2) and [p.inmap for p in D.players_of(fr)] == [False, False], str(A.players_place(fr)))
slot, t = FakeSlot(), T()
t.frames = 99999
for k in range(30 * 6):
    now = 8000.0 + k / 30
    fr = frame_of([player("b1", 1, (203.4, -10.2, -199.0))], [player("o1", 3, (0.0, 0.0, 0.0), loaded=False)])
    # (the game's follow view: its number 0 is the player that is not there, its number 1 the one in the war room)
    fr["player"]["vr_position"] = [1.9, 1.6, 0.0] if slot.followNum == 0 else [201.2, -10.1, -197.0]
    A.room_camera_tick(slot, t, json.dumps(fr).encode(), now)
    step(slot, now)
follows = [(round(p[2] - 8000.0, 2), p[1].get("num")) for p in slot.posts if p[0] == "/camera_mode" and p[1].get("mode") == "follow"]
check("the follow view given a player that is not there is given the next one after FOLLOW_SETTLE, and stays with that",
      [n for _, n in follows] == [0, 1] and A.FOLLOW_SETTLE <= follows[1][0] - follows[0][0] <= A.FOLLOW_SETTLE + 0.3, str(follows))
slot, t = FakeSlot(), T()
t.frames = 99999
for k in range(30 * 6):
    now = 8100.0 + k / 30
    fr = frame_of([player("b1", 1, (203.4, -10.2, -199.0))], [player("o1", 3, (0.0, 0.0, 0.0), loaded=False)])
    fr["player"]["vr_position"] = [1.9, 1.6, 0.0]  # (whatever number it is given, the game shows nobody)
    A.room_camera_tick(slot, t, json.dumps(fr).encode(), now)
    step(slot, now)
follows = [p[1].get("num") for p in slot.posts if p[0] == "/camera_mode" and p[1].get("mode") == "follow"]
check(f"... and with nobody behind any number it tries each once more and then waits ({len(follows)} requests in 6 s)",
      len(follows) == 3, str(follows))


# ---- the camera setting is read again while recording: the camera can be taken from the director in mid-match ----

import tempfile  # noqa: E402

folder = tempfile.mkdtemp(prefix="camera_test_")
keep_file, A.SETTINGS_FILE = A.SETTINGS_FILE, os.path.join(folder, "settings.json")
A.CAMERA = "director"
A._cameraSetting[:] = [0.0, None]
with open(A.SETTINGS_FILE, "w", encoding="utf-8") as fh:
    json.dump({"camera": "game"}, fh)
A.camera_setting(9000.0)
became = A.CAMERA
slot, t = FakeSlot(), T()
t.frames = 99999
slot.camTaken = True
slot.cam = A.CameraLink(slot)
slot.cam.mode = "api"
slot.cam.show(((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 5.0), (0.0, 0.0, 0.0), 0.9, 1, 9000.0))
for k in range(10):
    fr = frame_of([player("b1", 1, (0.0, 0.0, k * 0.1))], [player("o1", 3, (5.0, 0.0, 0.0))])
    A.room_camera_tick(slot, t, json.dumps(fr).encode(), 9000.0 + k / 30)
    step(slot, 9000.0 + k / 30, "play")
check('"camera": "game" written into the settings file in mid-match takes a game whose camera is ours to the follow view',
      became == "game" and slot.cam.pose is None and any(p[0] == "/camera_mode" and p[1].get("mode") == "follow" for p in slot.posts)
      and not any(p[0] == "/camera_transform" for p in slot.posts), str((became, [p[:2] for p in slot.posts])))
with open(A.SETTINGS_FILE, "w", encoding="utf-8") as fh:
    json.dump({"camera": "director"}, fh)
os.utime(A.SETTINGS_FILE, (9100.0, 9100.0))
A.camera_setting(9010.0)
check("... and changed back it gives the camera to the director again", A.CAMERA == "director")
# The capture loop does not wait for that look at the file (it is on a network share that takes seconds to answer at
# times, and waiting froze the recording and the camera): it is done on a thread of its own.
with open(A.SETTINGS_FILE, "w", encoding="utf-8") as fh:
    json.dump({"camera": "room"}, fh)
os.utime(A.SETTINGS_FILE, (9200.0, 9200.0))
slow_look, real_getmtime = [], os.path.getmtime


def held_up(path):  # (a share that takes 0.3 s to say when the file was changed)
    import time as _t
    _t.sleep(0.3)
    return real_getmtime(path)


import time as _time  # noqa: E402

os.path.getmtime = held_up
began = _time.perf_counter()
A.camera_setting_soon(9020.0)
A.camera_setting_soon(9020.1)  # (while the first look is under way: no second one)
took = _time.perf_counter() - began
during = A.CAMERA
for _ in range(100):
    if A.CAMERA == "room" and not A._cameraChecking[0]:
        break
    _time.sleep(0.02)
os.path.getmtime = real_getmtime
check(f"the capture loop's look at the settings file does not hold it up (it came back in {1000 * took:.0f} ms from a file "
      f"that took 300 ms to answer) and the change still arrives",
      took < 0.1 and during == "director" and A.CAMERA == "room" and not A._cameraChecking[0], str((took, during, A.CAMERA)))
A.CAMERA = "director"
A.SETTINGS_FILE = keep_file
try:
    os.remove(os.path.join(folder, "settings.json"))
    os.rmdir(folder)
except OSError:
    pass


# ---- the sender ---------------------------------------------------------------------------------------------

def sender_run(fps, seconds=6.0, speed=(3.0, 0.0, 0.0), late=0):
    """A game drawing `fps` frames a second, a capture giving a new pose about 30 times a second (unevenly, as
    live: 30-65 ms apart) and the sender asking twice a frame. Returns, for every frame of the
    game, the camera it was given (x) - `late`: the game answers that many frames after it has taken the request.
    (When the sender asks is its thread's business, CameraLink.pump: live_test.py checks that against a stand-in
    for the game.)"""
    random.seed(11)
    F = 1.0 / fps
    slot = FakeSlot()
    link = A.CameraLink(slot)
    link.mode = "api"
    link.frame = F
    t0 = 100.0
    link.answerAt = t0
    pending = []      # (the frame boundary at which the game takes it, payload)
    out = []
    pose_at = t0
    link.show(((0.0, 0.0, 0.0), speed, (0.0, 0.0, 50.0), speed, 0.9, 1, t0))
    k = 0
    t = t0
    cam = None
    while t < t0 + seconds:
        t = t0 + k * F / 2 + random.uniform(0.0, 0.004)      # the sender: twice a frame, not exactly
        k += 1
        if t >= pose_at:                                      # the capture: a new pose, worked out from a frame
            age = random.uniform(0.0, 0.03)                   # that is a little old already
            at = tuple(speed[i] * (pose_at - t0) for i in range(3))
            link.show((at, speed, (at[0], 0.0, 50.0), speed, 0.9, 1, pose_at))
            pose_at += random.choice((0.031, 0.033, 0.035, 0.063, 0.033)) + age * 0
        boundary = t0 + math.ceil((t - t0) / F) * F          # the game takes it at its next frame
        while pending and pending[0][0] <= t:
            b, payload = pending.pop(0)
            cam = payload
            link.answered(("/camera_transform", payload), True, b + late * F)
            out.append((b, payload["px"]))
        what = link.next(t)
        if what is not None:
            pending.append((boundary, what[1]))
    frames = {}
    for b, x in out:
        frames[round((b - t0) / F)] = x                       # the last request taken in a frame is the one used
    return [frames[i] for i in sorted(frames)], F


for fps in (32, 60, 90):
    xs, F = sender_run(fps)
    steps = [b - a for a, b in zip(xs, xs[1:])][int(fps):]    # (after the first second)
    want = 3.0 * F
    check(f"a game at {fps} frames/s: every frame gets a new camera and a steady 3 m/s is the same step in each "
          f"({1000 * min(steps):.1f} .. {1000 * max(steps):.1f} mm, {1000 * want:.1f} wanted; {len(xs)} frames)",
          len(xs) > 5.5 * fps and max(abs(s - want) for s in steps) < 0.012, str((min(steps), max(steps), len(xs))))
xs, F = sender_run(32, late=1)
steps = [b - a for a, b in zip(xs, xs[1:])][32:]
check(f"... also when the game answers a frame late ({1000 * min(steps):.1f} .. {1000 * max(steps):.1f} mm)",
      max(abs(s - 3.0 * F) for s in steps) < 0.012)

slot = FakeSlot()
link = A.CameraLink(slot)
link.mode = "api"
link.frame = 1 / 32
link.answerAt = 100.0
pose = ((0.0, 0.0, 0.0), (3.0, 0.0, 0.0), (0.0, 0.0, 5.0), (3.0, 0.0, 0.0), 0.9, 1, 100.0)
link.show(pose)
a = link.next(100.001)
b = link.next(100.012)
c = link.next(100.001 + 1 / 32)
check("two requests in the same frame of the game are one (the second is not sent), the next frame's differs",
      a is not None and b is None and c is not None and c[1] != a[1], str((a, b, c)))
check("the camera is worked out for the middle of the frame it will be used in (moving 3 m/s: 1.5 frames ahead of the pose)",
      abs(a[1]["px"] - 3.0 * 1.5 / 32) < 0.002, str(a[1]["px"]))
# a pose far from where the camera is: put there at once, not flown there through whatever lies between
link.show(((40.0, 0.0, 0.0), (0.0, 0.0, 0.0), (40.0, 0.0, 5.0), (0.0, 0.0, 0.0), 0.9, 1, 100.1))
link.answerAt = 100.1
moved = link.next(100.101)
check(f"a place more than CAMERA_SNAP from the camera is taken at once (the same camera id): x = {moved[1]['px']}",
      moved is not None and abs(moved[1]["px"] - 40.0) < 0.01, str(moved))
# turning: never faster than CAMERA_MAX_TURN, by the game's frames
link = A.CameraLink(FakeSlot())
link.mode = "api"
link.frame = 1 / 60
link.answerAt = 200.0
link.show(((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 5.0), (0.0, 0.0, 0.0), 0.9, 1, 200.0))
first = link.next(200.001)
rates = []
prev = forward_of(first[1])
for k in range(1, 240):
    link.answerAt = 200.0 + k / 60
    link.show(((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (5.0, 0.0, -5.0), (0.0, 0.0, 0.0), 0.9, 1, 200.0 + k / 60))  # now behind it
    got = link.next(200.001 + k / 60)
    if got is None:
        continue
    f = forward_of(got[1])
    rates.append(angle(f, prev) * 60)
    prev = f
check(f"a camera asked to look behind itself turns there at {max(rates):.0f} deg/s at most, and gets there (to within "
      f"the {A.CAMERA_DEAD:.0f} degrees it leaves be)",
      max(rates) <= A.CAMERA_MAX_TURN * 1.05 and angle(prev, D._unit((5.0, 0.0, -5.0))) < A.CAMERA_DEAD + 2.0, str((max(rates), prev)))
# a calm operator: what it looks at swaying about the middle of the picture does not turn the camera at all
link = A.CameraLink(FakeSlot())
link.mode = "api"
link.frame = 1 / 60
link.answerAt = 300.0
link.show(((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 10.0), (0.0, 0.0, 0.0), 0.9, 1, 300.0))
first = forward_of(link.next(300.001)[1])
sway, most = 0.75 * A.CAMERA_DEAD, 0.0
for k in range(1, 240):
    link.answerAt = 300.0 + k / 60
    x = 10.0 * math.tan(math.radians(sway)) * math.sin(k / 60 * 2 * math.pi * 0.8)
    link.show(((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (x, 0.0, 10.0), (0.0, 0.0, 0.0), 0.9, 1, 300.0 + k / 60))
    got = link.next(300.001 + k / 60)
    if got is not None:
        most = max(most, angle(forward_of(got[1]), first))
check(f"what it looks at swaying {sway:.0f} degrees either side of the middle of the picture does not turn the camera "
      f"(it turned {most:.2f} degrees)", most < 0.05, str(most))
# a camera that failed CAMERA_MAX_FAILS times is left alone
slot = FakeSlot()
link = A.CameraLink(slot)
link.show(pose)
for k in range(A.CAMERA_MAX_FAILS):
    what = link.next(200.0 + 40 * k)
    link.answered(what, False, 200.0 + 40 * k, "test")
check("after CAMERA_MAX_FAILS failures in a row the log says so and nothing more is counted",
      link.fails == A.CAMERA_MAX_FAILS and len(slot.logs) == 2, str(slot.logs))


# ---- whole replays -----------------------------------------------------------------------------------------

def replay_of(folder, fullest=False):
    """the newest replay of that map with a celebration room in it (fullest: the biggest of the newest six - a match
    with many players in it, where the newest may be one against one)"""
    lines, path = [], None
    newest = sorted(glob.glob(os.path.join(A.replay_root(), folder, "*.echoreplay")), key=os.path.getmtime, reverse=True)[:6]
    for path in sorted(newest, key=os.path.getsize, reverse=True) if fullest else newest:
        with zipfile.ZipFile(path) as z:
            lines = z.read([n for n in z.namelist() if n.endswith(".echoreplay")][0]).split(b"\n")
        # (a match its players left before the end has no room: dyson 2026-11-12 21-50-20)
        if len(lines) > 6000 and any(b"\t" in ln and A.players_place(json.loads(ln.split(b"\t", 1)[1]))[0] == "room"
                                     for ln in lines[-3000::15]):
            break
    return path, lines


def feed(slot, t, lines, shift=0.0, limit=None, seen=None):
    """Feed a replay's frames through the camera tick, as capture() does. The game is taken to show the camera
    where the sender last put it (the replay has the camera of the day it was recorded). `seen`: filled with
    where players' heads have been - and the straight line between two frames where a player flew on during a
    hiccup of the capture (not where its position was put right: that is a gap, see Trail.add)."""
    n = 0
    first_room = last = lastT = None
    places = {}
    was = {}  # userid -> (head position, velocity)
    for ln in lines[:limit]:
        if b"\t" not in ln:
            continue
        ts, body = ln.split(b"\t", 1)
        t.frames += 1
        n += 1
        now = datetime.strptime(ts.decode()[:26], "%Y-%m-%d %H:%M:%S.%f").timestamp() + shift
        last = now
        frame = json.loads(body)
        place = A.players_place(frame, slot.roomSince is not None)[0]
        places[place] = places.get(place, 0) + 1
        if first_room is None and place == "room":
            first_room = now
        if seen is not None:
            dt = now - lastT if lastT is not None else 1 / 30
            for team in frame["teams"][:2]:
                for p in team.get("players") or []:
                    h, v = p["head"]["position"], p.get("velocity") or [0.0, 0.0, 0.0]
                    points = [h]
                    old = was.get(p.get("userid"))
                    if old is not None:
                        d = math.dist(h, old[0])
                        fly = v if math.hypot(*v) > 1.5 else old[1]
                        speed = math.hypot(*fly)
                        along = speed > 1.5 and d < speed * D.LAG_MOST and D._cos(fly, D._sub(h, old[0])) > 0.6
                        if 0.5 < d <= D.TRAIL_JUMP and (d <= max(D.TRAIL_GAP, D.TRAIL_SPEED * dt) or along):
                            steps = int(d / 0.5) + 1
                            points += [[old[0][i] + (h[i] - old[0][i]) * k / steps for i in range(3)] for k in range(1, steps)]
                    was[p.get("userid")] = (h, v)
                    for q in points:
                        seen.setdefault((int(q[0] // 1.5), int(q[1] // 1.5), int(q[2] // 1.5)), []).append(q)
        lastT = now
        link = slot.cam
        if link is not None and link.mode == "api" and link.pose is not None and link.at is not None:
            frame.setdefault("player", {})["vr_position"] = list(link.at)
        shim.frame = frame
        A.room_camera_tick(slot, t, body, now)
        step(slot, now, place)
    return n, first_room, last, places


def been(seen, x, y, z, within=1.2):
    """a player's head has been within `within` metres of that place"""
    cx, cy, cz = int(x // 1.5), int(y // 1.5), int(z // 1.5)
    w2 = within * within
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for dz in (-1, 0, 1):
                for h in seen.get((cx + dx, cy + dy, cz + dz), ()):
                    if (h[0] - x) ** 2 + (h[1] - y) ** 2 + (h[2] - z) ** 2 <= w2:
                        return True
    return False


def whole_replays():
    lines = []
    if not any(glob.glob(os.path.join(A.replay_root(), folder, "*.echoreplay")) for folder in MAPS):
        print(f"SKIP whole replays: none in {A.replay_root()} (<map>/*.echoreplay)")
        return
    for mode in ("room", "director"):
        A.CAMERA = mode
        for folder, mapname in MAPS.items():
            path, lines = replay_of(folder)
            if not lines:
                print(f"SKIP [{mode}] {folder}: no replay of this map")
                continue
            slot, t = FakeSlot(), T()
            t.frames = 0
            errors.clear()
            seen = {}
            n, first_room, last, places = feed(slot, t, lines, seen=seen)
            posts = slot.posts
            tag = f"[{mode}] {folder} {os.path.basename(path)[1:20]} ({n} frames, {places})"
            room_at = next((i for i, p in enumerate(posts) if p[:2] == ("/ui_visibility", {"enabled": False})), None)
            if first_room is None or room_at is None:
                check(tag + ": has a celebration room to check", False, "no room in this replay")
                continue
            before, after = posts[:room_at], posts[room_at:]
            if mode == "room":
                check(tag + ": camera untouched until the room", not before, str([p[:2] for p in before[:3]]))
            else:
                moves = [p for p in before if p[0] == "/camera_transform"]
                modes = [p for p in before if p[0] == "/camera_mode"]
                check(tag + f": director ran the match ({len(moves)} camera updates, no errors)",
                      len(moves) > 1000 and slot.director not in (None, False) and not errors, str(errors[:1]))
                # where the camera stood: only where a player's head had been - in this match, or (behind its player, in
                # the war rooms) in the saved replays the map of free space is made of - or on one of the game's own
                # fixed cameras
                fixed = [c[:3] for c in G.STATIC_CAMERAS[mapname]]
                space, rooms = D.FreeSpace.of(mapname), D.Rooms.of(mapname)

                def in_room(at):
                    r = rooms.room_of(at) if rooms is not None else None
                    return r is not None and r.known(at)

                bad = [p for p in moves if not (any(math.dist((p[1]["px"], p[1]["py"], p[1]["pz"]), c) < 0.3 for c in fixed)
                                                or (space is not None and space.known((p[1]["px"], p[1]["py"], p[1]["pz"])))
                                                or in_room((p[1]["px"], p[1]["py"], p[1]["pz"]))
                                                or been(seen, p[1]["px"], p[1]["py"], p[1]["pz"]))]
                check(tag + f": the camera only ever stood where a player has been (within 1.2 m of this match's players, or "
                      f"in a cube of the map of free space), or on one of the game's fixed cameras ({len(moves) - len(bad)} of "
                      f"{len(moves)})", len(bad) <= len(moves) * 0.0005,
                      str([(round(p[1]['px'], 1), round(p[1]['py'], 1), round(p[1]['pz'], 1)) for p in bad[:3]]))
                c = slot.director.counts
                check(tag + f": the camera was behind its player {100 * c['behind'] / max(1, c['on a player']):.0f}% of the time on a "
                      f"player (on the player's own path alone it was 57%)", c["behind"] >= 0.7 * c["on a player"],
                      str((c["behind"], c["on a player"], c["chase"], c["chase off"])))
                onfixed = sum(1 for p in moves if any(math.dist((p[1]["px"], p[1]["py"], p[1]["pz"]), c) < 0.3 for c in fixed))
                check(tag + f": every camera update carries a field of view ({100 * onfixed / max(1, len(moves)):.0f}% of them from a fixed camera)",
                      all(0.4 <= p[1]["fovy"] <= 1.15 for p in moves))
                # turning and moving within one camera, by the clock of the game's frames the sender works to
                turn = glide = 0.0
                still = pairs = 0
                for a, b in zip(moves, moves[1:]):
                    dt = b[5] - a[5]
                    if a[4] != b[4] or not 0.005 < dt <= 0.11:
                        continue
                    pairs += 1
                    moved = math.dist((a[1]["px"], a[1]["py"], a[1]["pz"]), (b[1]["px"], b[1]["py"], b[1]["pz"]))
                    if moved > A.CAMERA_SNAP:
                        continue  # (put there at once: not a move)
                    turn = max(turn, angle(forward_of(a[1]), forward_of(b[1])) / dt)
                    glide = max(glide, moved / dt)
                    still += moved < 0.004
                check(tag + f": the camera never turns faster than {A.CAMERA_MAX_TURN:.0f} deg/s within one camera (fastest {turn:.0f})",
                      turn <= A.CAMERA_MAX_TURN * 1.1)
                check(tag + f": ... nor flies faster than {D.CATCH_UP + 8:.0f} m/s (fastest {glide:.1f}); it stands still in "
                      f"{100 * still / max(1, pairs):.0f}% of its updates", glide <= D.CATCH_UP + 8.0)
                check(tag + ": only the camera modes 'api' and 'follow' are used", all(p[1].get("mode") in ("api", "follow") for p in modes))
                # everybody in the war rooms -> the camera with them: ours in a war room (or the game's follow view where
                # it knows no place there), and no camera of ours left in the empty map
                waits = [p for p in before if p[3] == "wait"]
                if places.get("wait", 0) > 60:
                    spells, lastAt = [], None
                    for p in waits:
                        if lastAt is None or p[2] - lastAt > 1.0:
                            spells.append([p[2], 0, 0])
                        lastAt = p[2]
                        if p[0] == "/camera_transform" and p[2] - spells[-1][0] > A.WAIT_AFTER + 0.5:
                            at = (p[1]["px"], p[1]["py"], p[1]["pz"])
                            spells[-1][1 if in_room(at) else 2] += 1
                    ours = sum(s[1] for s in spells)
                    follows = sum(1 for p in waits if p[1].get("mode") == "follow")
                    check(tag + f": while everybody is in the war rooms the camera is with them ({ours} camera updates of ours "
                          f"in a war room, the game's follow view asked {follows} times; {sum(s[2] for s in spells)} camera "
                          f"updates of ours elsewhere later than {A.WAIT_AFTER + 0.5:.1f} s into a wait)",
                          (ours or follows) and not sum(s[2] for s in spells))
                # in play the follow view only after FOLLOW_AFTER without anything to show (no flicking to and fro)
                flick = 0
                for i, p in enumerate(posts[:room_at]):
                    if p[0] == "/camera_mode" and p[1].get("mode") == "follow" and p[3] == "play":
                        back = next((q for q in posts[i + 1:room_at] if q[0] == "/camera_mode"), None)
                        flick += back is not None and back[1].get("mode") == "api" and back[2] - p[2] < 0.5
                check(tag + f": the picture never flicks to the game's follow view and back within half a second ({flick} times)", flick == 0)
                c = slot.director.counts
                print(f"     {c['subjects']} trail views ({c['turned']} had by turning), {c['static']} fixed-camera views "
                      f"({c['crowd']} for a crowd), {c['cameras']} cuts, {c['nearer']} times nearer for a wall; "
                      f"cuts within a view: { {k[5:]: v for k, v in c.items() if k.startswith('cut: ') and v} }")
            shots = [p[1]["fovy"] for p in after if p[0] == "/camera_transform" and p[1]["px"] > 150]
            check(tag + f": room: overlay off, players shot then scores ({shots.count(0.8)} + {shots.count(0.55)} sends)",
                  shots and shots[0] == 0.8 and (0.55 in shots or last - first_room < 6.5) and shots == sorted(shots, reverse=True), str(shots[:6]))
            tail = [p for p in after if p[0] in ("/camera_mode", "/ui_visibility")][1:]
            played_on = any(p[0] == "/camera_transform" and p[1]["px"] < 150 for p in after) or any(p[1].get("mode") == "follow" for p in tail)
            check(tag + ": after the room the overlay comes back if the game goes on, and nothing else is switched",
                  all(p[1].get("mode") in ("follow", "api") or p[:2] == ("/ui_visibility", {"enabled": True}) for p in tail)
                  and (not played_on or any(p[:2] == ("/ui_visibility", {"enabled": True}) for p in tail)), str([p[:2] for p in tail[:4]]))
            if mode == "room":
                # the same game goes on into a match in play: the game's follow view, moved on every FOLLOW_SWITCH seconds
                slot.posts.clear()
                t2 = T()
                t2.frames = 0
                feed(slot, t2, lines, shift=10_000, limit=30 * 60 * 3)
                nums = [p[1].get("num") for p in slot.posts if p[0] == "/camera_mode" and p[1].get("mode") == "follow"]
                put = {(p[1]["px"], p[1]["py"], p[1]["pz"]) for p in slot.posts if p[0] == "/camera_transform"}
                check(tag + f": a game kept after the room gets the follow view, moved on in turn ({len(nums)} times), and "
                      f"our camera is not put anywhere new ({len(put)} place(s): the room shot it still had)",
                      len(nums) >= 3 and len(set(nums)) >= 2 and len(put) <= 2, str((nums[:12], sorted(put)[:4])))
    # fixed cameras switched off: trail views only (a full Dyson match has fixed-camera views when they are on)
    path, dyson = replay_of("dyson", fullest=True)
    if dyson:
        A.CAMERA, A.CAMERA_FIXED = "director", False
        slot, t = FakeSlot(), T()
        t.frames = 0
        errors.clear()
        feed(slot, t, dyson, limit=7000)
        c = slot.director.counts if slot.director else {}
        check(f"fixed cameras switched off: the director shows trail views only ({c.get('subjects')} of them, "
              f"{c.get('static')} fixed-camera views)", slot.director and c["subjects"] > 5 and c["static"] == 0 and not errors, str(errors[:1]))
        A.CAMERA_FIXED = True
    # a director that fails must not cost the recording: it is switched off and the follow view takes over
    if lines:
        A.CAMERA = "director"

        class Boom:
            pose = None
            follow = False

            def tick(self, frame, now):
                raise RuntimeError("test failure")

            def lost(self):
                pass

        slot, t = FakeSlot(), T()
        t.frames = 0
        slot.director = Boom()
        slot.camTaken = True
        errors.clear()
        feed(slot, t, lines, limit=30 * 60 * 2)
        check("a failing director is switched off, logged once, and the follow view takes over",
              slot.director is False and len(errors) == 1 and any(p[0] == "/camera_mode" and p[1].get("mode") == "follow" for p in slot.posts), str(errors))


if "--quick" not in sys.argv:
    whole_replays()
A.CAMERA = "game"
print("\nALL PASS" if ok else f"\nFAILURES: {len(failed)}\n  " + "\n  ".join(failed))
sys.exit(0 if ok else 1)
