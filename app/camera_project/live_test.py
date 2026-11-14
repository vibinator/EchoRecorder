"""The program itself, run against a stand-in for a spectator game.

    python live_test.py [replay] [--port N] [--fps N]     (about a minute and three quarters: it is played in real time)

camera_test.py checks the camera code by stepping it by hand. This checks spectator_camera.py as it runs: it is
started in its own folder as a process of its own, and a stand-in on a port of this PC (6791 unless given) answers it
as the game's API does. GET /session gives the frames of a saved match, POST /camera_mode, /camera_transform and
/ui_visibility are taken as one of "its frames" begins (it draws 30 a second unless --fps says otherwise, not
quite evenly - see TAKING and JITTER below), answered as the next one begins and noted; once it has been given
the camera it reports the camera where it was last put, as the game does. Nothing is sent anywhere else.

The match is played in two parts, with a few seconds of "not in a match" between them:

    part 1   the end of a wait in the war rooms and the 34 s of play after it; in the middle of that the settings
             file is made to say {"camera": "game"} and then "director" again
    part 2   the last 36 s of play, then the celebration room; 14 s into it the program gets Ctrl+C

What the program sent is then checked: war rooms -> a steady camera of its own in a war room (the game's follow view
where it knows no place there); play -> the camera handed over and placed where players have been (in this match, or
in the saved matches map_free.py is made of) or on one of the game's fixed cameras, moving smoothly; "game" in the settings file -> it lets
go within seconds; celebration room -> the overlay off and the two room shots; not in a match -> nothing sent;
Ctrl+C -> the game left in its follow view with its overlay back.

The replay: the one named, or the newest in the replay folder (see ecranked_paths.py) that has a wait in the war
rooms followed by play, and a celebration room. What this cannot show is the picture: that takes a real game.
"""
import bisect
import glob
import http.server
import json
import math
import os
import random
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import spectator_camera as S  # noqa: E402  (read only: which place a frame is, the room shots, the fixed cameras)

GEO = S.camera_director.map_geometry if S.camera_director is not None else None
FPS = int(sys.argv[sys.argv.index("--fps") + 1]) if "--fps" in sys.argv else 30
GAME_FRAME = 1.0 / FPS    # the stand-in "draws" this many frames a second (30: a spectator game sharing a PC with others)
# How the stand-in takes requests - as the game does, by what a match recorded live on 2026-11-12 showed. It looks
# at its connections as each of its frames begins: the answers that are due go out and the requests that have come
# are taken. One that reaches it while it is still at that may be taken there and then or not until the next
# frame - a toss-up (it is taken at once if it comes within a part of TAKING seconds, drawn anew for every request).
# A camera request is used from the frame it is taken in and answered as the next one begins. And its frames are
# not all of one length: each is up to JITTER longer or shorter than GAME_FRAME.
TAKING = 0.0015
JITTER = 0.07
# The share of the frames in which the camera moves that go without a new camera: a frame that gets none holds the
# picture, and the next one jumps twice as far. By what the game says of its camera (player.vr_position), live on
# 2026-11-12 the sender of that day - a request the moment the game's answers came, so right into the toss-up - left
# one frame in four without; a sender that asked twice a frame, timed between the toss-ups, was tried that evening,
# the game said the same of its camera (22 %), and it was taken back. The recorder sends one request a frame again,
# and against this stand-in 18-22 % of the frames in which the camera moves get none. Pictures taken of the real
# game say otherwise: in 833 pairs of pictures taken a frame apart while the camera moved (three matches recorded on
# 2026-11-13) the picture never stood still. So that share is reported here (NOTE), not judged.
HELD_NOTE = 0.25
WAIT = 8.0                # seconds of the war rooms part 1 begins with (less if the wait was shorter)
PLAY1 = 34.0              # seconds of play in part 1
LET_GO, TAKE_BACK = 12.0, 20.0   # ... into which the settings file says "game", and "director" again
LOBBY = 4.0               # seconds not in a match between the parts
PLAY2 = 36.0              # seconds of play before the celebration room in part 2 (the room is only looked for after 30)
ROOM = 14.0               # seconds in the celebration room before Ctrl+C
ok = True


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""), flush=True)


def note(text):
    """something measured that is not a pass or a fail (see HELD_NOTE)"""
    print("NOTE " + text, flush=True)


# ---- the match -------------------------------------------------------------------------------------------

def load(path):
    """(times, frames as sent by the game, where the players are in each, map name) of a saved replay"""
    with zipfile.ZipFile(path) as z:
        lines = z.read([n for n in z.namelist() if n.endswith(".echoreplay")][0]).split(b"\n")
    times, bodies, places, mapname = [], [], [], None
    for line in lines:
        if b"\t" not in line:
            continue
        stamp, body = line.split(b"\t", 1)
        try:
            frame = json.loads(body)
            at = datetime.strptime(stamp.decode()[:26], "%Y-%m-%d %H:%M:%S.%f").timestamp()
        except ValueError:
            continue
        mapname = mapname or frame.get("map_name")
        times.append(at)
        bodies.append(body)
        places.append(S.players_place(frame)[0])
    return times, bodies, places, mapname


def parts_of(times, places):
    """(first frame of play after a wait in the war rooms, first frame of the celebration room), or None. The play
    must go on for the PLAY1 seconds of part 1: one against one, a match can be down to one player in the map within
    seconds (7C2E5788, 2026-11-12), and there is then nothing for the camera to be put on."""
    room = next((i for i in range(len(places) - 30) if all(p == "room" for p in places[i:i + 30])), None)
    n = int(PLAY1 * S.FRAMERATE)
    go = next((i for i in range(1, len(places) - n) if places[i] == "play" and places[i - 1] == "wait"
               and places[max(0, i - 60):i].count("wait") >= 45 and places[i:i + 300].count("play") >= 240
               and places[i:i + n].count("play") >= 0.9 * n), None)
    if room is None or go is None or times[room] - times[go] < PLAY1 + PLAY2:
        return None
    return go, room


args, skip = [], False
for a in sys.argv[1:]:  # (what is neither an option nor an option's number is the replay)
    if not skip and not a.startswith("--"):
        args.append(a)
    skip = a in ("--port", "--fps")
port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 6791
if args:
    candidates = args[:1]
else:
    candidates = sorted(glob.glob(os.path.join(S.replay_root(), "*", "*.echoreplay")), key=os.path.getmtime, reverse=True)[:8]
    if not candidates:
        print(f"SKIP: no replay named and none in {S.replay_root()} (<map>/*.echoreplay)")
        sys.exit(0)
replay = found = None
for replay in candidates:
    times, bodies, places, mapname = load(replay)
    found = parts_of(times, places)
    if found:
        break
if not found:
    print(f"SKIP: no replay with a wait in the war rooms followed by {PLAY1:.0f} s of play, and a celebration room at its "
          f"end ({len(candidates)} looked at)")
    sys.exit(0)
if GEO is None:
    print("FAIL camera_director.py could not be loaded")
    sys.exit(1)
go, room = found
wait_from = go
while wait_from > 0 and places[wait_from - 1] == "wait" and times[go] - times[wait_from - 1] <= WAIT:
    wait_from -= 1
part1 = (times[wait_from], times[go] + PLAY1)
part2 = (times[room] - PLAY2, times[-1])
began_play = times[go] - part1[0]          # seconds after the start at which the round begins
len1 = part1[1] - part1[0]
start2 = len1 + LOBBY                      # ... part 2 begins
room_at = start2 + PLAY2                   # ... the players are in the celebration room
ctrl_c = room_at + ROOM                    # ... the program gets Ctrl+C
let_go, take_back = began_play + LET_GO, began_play + TAKE_BACK
print(f"{os.path.basename(replay)[:21]} {mapname}: {len(times)} frames. Part 1: {began_play:.0f} s in the war rooms and "
      f"{PLAY1:.0f} s of play; part 2: {PLAY2:.0f} s of play and the celebration room; Ctrl+C after {ctrl_c:.0f} s", flush=True)


# ---- the stand-in game -----------------------------------------------------------------------------------

class Frames:
    """The moments the stand-in's frames begin (see TAKING and JITTER)."""
    lock = threading.Lock()
    begin = [time.time()]
    dice = random.Random(7)

    @classmethod
    def at(cls, t):
        """(the number of the frame the moment t lies in, when that frame began)"""
        with cls.lock:
            while cls.begin[-1] <= t:
                cls.begin.append(cls.begin[-1] + GAME_FRAME * (1.0 + cls.dice.uniform(-JITTER, JITTER)))
            k = bisect.bisect_right(cls.begin, t) - 1
            return k, cls.begin[k]

    @classmethod
    def begins(cls, k):
        with cls.lock:
            while len(cls.begin) <= k:
                cls.begin.append(cls.begin[-1] + GAME_FRAME * (1.0 + cls.dice.uniform(-JITTER, JITTER)))
            return cls.begin[k]

    @classmethod
    def takes(cls, t):
        """The number of the frame in which a request that came at the moment t is taken."""
        k, began = cls.at(t)
        with cls.lock:
            return k if t - began < TAKING * cls.dice.random() else k + 1


class Game:
    t0 = None           # when the match begins to be played (None: not yet - "not in a match")
    mode = None         # the camera mode last asked for
    pose = None         # where the camera was last put in "api" mode
    overlay = True
    posts = []          # (seconds after the start, path, payload, what the players were doing then, the frame it is used from)
    samples = []        # the players of every frame given: [(player, head position, velocity)]
    dropped = 0         # connections the program dropped instead of closing
    lock = threading.Lock()

    @classmethod
    def now(cls):
        """(seconds after the start, index of the frame the game is at - None when it is not in a match, phase)"""
        if cls.t0 is None or time.time() < cls.t0:
            return -1.0, None, "before"
        el = time.time() - cls.t0
        if el < len1:
            at, part = part1[0] + el, "1"
        elif el < start2:
            return el, None, "lobby"
        else:
            at, part = part2[0] + el - start2, "2"
        if at > times[-1] + 0.5:
            return el, None, "over"
        i = min(len(times) - 1, max(0, bisect.bisect_right(times, at) - 1))
        if part == "2" and i >= room:
            return el, i, "2-room"  # (also when players fly out of the place they stand in: they are still in the room)
        return el, i, part + "-" + str(places[i])


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def answer(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        el, i, phase = Game.now()
        if self.path != "/session" or i is None:
            self.answer(404, b'{"err_code":-6,"err_description":"Endpoint is restricted in this match type"}')
            return
        frame = json.loads(bodies[i])
        with Game.lock:
            Game.samples.append([(p.get("userid") or p.get("name"), p["head"]["position"], p.get("velocity"))
                                 for team in (frame.get("teams") or [])[:2] for p in team.get("players") or []
                                 if isinstance((p.get("head") or {}).get("position"), list)])
            if Game.mode == "api" and Game.pose is not None:
                frame.setdefault("player", {})["vr_position"] = list(Game.pose)
        self.answer(200, json.dumps(frame, separators=(",", ":")).encode())

    def do_POST(self):
        try:
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            self.answer(400, b"{}")
            return
        el, i, phase = Game.now()
        taken = Frames.takes(time.time())  # which of the stand-in's frames takes it: the one that uses it first
        with Game.lock:
            Game.posts.append((el, self.path, payload, phase, taken))
            if self.path == "/camera_mode":
                Game.mode = payload.get("mode")
            elif self.path == "/camera_transform":
                Game.pose = (payload.get("px"), payload.get("py"), payload.get("pz"))
            elif self.path == "/ui_visibility":
                Game.overlay = bool(payload.get("enabled"))
        time.sleep(max(0.0, Frames.begins(taken + 1) - time.time()))  # answered as the frame after that begins
        self.answer(200, b"{}")


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32

    def handle_error(self, request, client_address):
        Game.dropped += 1  # (counted, not printed as a traceback)


try:
    server = Server(("127.0.0.1", port), Handler)
except OSError as e:
    print(f"FAIL port {port} cannot be used for the stand-in ({e}): give another with --port")
    sys.exit(1)
threading.Thread(target=server.serve_forever, daemon=True).start()

# ---- the program, as a process of its own in its own folder -----------------------------------------------
settings = S.SETTINGS_FILE
own_settings = not os.path.exists(settings)  # (a settings file that is there already is somebody's: left alone)
code = ("import threading, _thread, runpy, sys\n"
        f"threading.Timer({ctrl_c + 2.0:.1f}, _thread.interrupt_main).start()  # (what Ctrl+C does)\n"
        f"sys.argv = ['spectator_camera.py', '--port', '{port}']\n"
        "runpy.run_path('spectator_camera.py', run_name='__main__')\n")
began = time.time()
child = subprocess.Popen([sys.executable, "-u", "-c", code], cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
Game.t0 = began + 2.0  # (until then: not in a match)
out = []


def reader():
    for raw in child.stdout:
        line = raw.decode(errors="replace").rstrip()
        out.append(line)
        print("      | " + line[:200], flush=True)


def say(value, at):
    """make the settings file say {"camera": value}, `at` seconds after the start"""
    time.sleep(max(0.0, Game.t0 + at - time.time()))
    with open(settings, "w", encoding="utf-8") as f:
        json.dump({"camera": value}, f)


threading.Thread(target=reader, daemon=True).start()
try:
    if own_settings:
        say("game", let_go)
        say("director", take_back)
    code = child.wait(timeout=max(5.0, Game.t0 + ctrl_c + 30 - time.time()))
except subprocess.TimeoutExpired:
    child.kill()
    code = "killed: it did not stop"
finally:
    if own_settings and os.path.exists(settings):
        os.remove(settings)
time.sleep(0.5)
server.shutdown()
text = "\n".join(out)
posts = list(Game.posts)

# ---- what it did -----------------------------------------------------------------------------------------
print(f"\nthe stand-in was asked for {len(Game.samples)} frames and given {len(posts)} camera requests", flush=True)
check(f"the program ended by itself after Ctrl+C (exit code {code})", code == 0)
check("nothing went wrong in it (no ERROR, no failed request, no traceback)",
      not any(w in text for w in ("ERROR", "failed", "Traceback", "left alone")), text[-300:])
for wanted in ("Everybody is in the war rooms - camera with the players there", "Camera director on",
               "Camera confirmed: the game shows it where it was put", "Celebration room - camera on the players and the scoreboard",
               "Waiting for the game to be in a match", "Stopping - leaving the game in its own follow view"):
    check(f'it said "{wanted}"', wanted in text)
check('it found the match twice ("In match": before and after the game was not in one)', text.count("In match") == 2,
      str(text.count("In match")))
check(f"it closed its connections to the game when it stopped ({Game.dropped} dropped)", Game.dropped == 0)

KEYS = {"px", "py", "pz", "qx", "qy", "qz", "qw", "fovy"}
moves = [p for p in posts if p[1] == "/camera_transform" and p[3] in ("1-play", "2-play")]

# the war rooms (the wait part 1 begins with; players may go back in for a moment later)
wait = [p for p in posts if p[3] == "1-wait" and p[0] < began_play]
ROOMS = S.camera_director.Rooms.of(mapname) if S.camera_director is not None else None
if ROOMS is not None and S.CAMERA_WAR_OWN:
    # a steady camera of its own in a war room: placed, every place in a room where players have been, few places
    placed = [p for p in wait if p[1] == "/camera_transform"]
    spots = {(round(p[2]["px"], 2), round(p[2]["py"], 2), round(p[2]["pz"], 2)) for p in placed}
    inside = all(ROOMS.room_of(s) is not None and ROOMS.room_of(s).known(s) for s in spots)
    check(f"war rooms: a steady camera of its own there ({len(placed)} camera requests from {len(spots)} place(s) in "
          f"{max(0.0, began_play - min((p[0] for p in wait), default=began_play)):.0f} s, each in a war room where players have "
          f"been), not the game's follow view", placed and inside and len(spots) <= 3
          and not any(p[1] == "/camera_mode" and p[2].get("mode") == "follow" for p in wait), str((sorted(spots)[:4], inside)))
else:
    check(f"war rooms: the camera is given to the game's follow view ({len(wait)} request(s)) and not placed",
          wait and all(p[1] == "/camera_mode" and p[2].get("mode") == "follow" for p in wait), str([p[1:3] for p in wait[:4]]))

# play, both parts
api = [p for p in posts if p[1] == "/camera_mode" and p[2].get("mode") == "api"]
check(f"play: the camera is handed over (mode api) and placed {len(moves)} times, first "
      f"{(moves[0][0] - began_play) if moves else -1:.1f} s after the round began",
      api and len(moves) > 500 and api[0][0] <= moves[0][0])
bad = [p for p in posts if p[1] == "/camera_transform" and (
    set(p[2]) != KEYS or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in p[2].values())
    or abs(math.sqrt(sum(p[2][k] ** 2 for k in ("qx", "qy", "qz", "qw"))) - 1.0) > 2e-3 or not 0.2 <= p[2]["fovy"] <= 1.6)]
check("every camera sent is whole: a position, a unit rotation and the field of view (without it the game zooms right in)",
      not bad, str(bad[:1]))

# Where players have been: their heads in every frame the game gave, and the straight line from one frame to the next
# wherever the camera itself takes that line for the player's path - the rule of Trail.add in camera_director.py, as
# in camera_test.py: a short move always, a longer one (the saved match has a hiccup: its recorder missed frames and
# the player flew on meanwhile) when it is along the player's flight and no further than a second of it. In the frame
# of such a jump the game gives no velocity: the one of the frame before counts.
D = S.camera_director
heads, hiccups, before = {}, 0, {}
for sample in Game.samples:
    for uid, pos, vel in sample:
        vel = vel if isinstance(vel, list) and len(vel) == 3 else [0.0, 0.0, 0.0]
        points = [pos]
        was = before.get(uid)
        if was is not None and was[0] != pos:
            step = [pos[i] - was[0][i] for i in range(3)]
            d = math.sqrt(sum(c * c for c in step))
            fly = vel if math.sqrt(sum(c * c for c in vel)) > 1.5 else was[1]
            speed = math.sqrt(sum(c * c for c in fly))
            along = speed > 1.5 and d < speed * D.LAG_MOST and sum(step[i] * fly[i] for i in range(3)) / (d * speed) > 0.6
            short = d <= max(D.TRAIL_GAP, D.TRAIL_SPEED / S.FRAMERATE)
            if 0.5 < d <= D.TRAIL_JUMP and (short or along):
                hiccups += not short
                n = int(d / 0.3) + 1
                points += [[was[0][i] + step[i] * k / n for i in range(3)] for k in range(1, n)]
        before[uid] = (pos, vel)
        for point in points:
            heads.setdefault(tuple(int(math.floor(c / 1.2)) for c in point), []).append(tuple(point))


def been(x, y, z, within=1.2):
    c = tuple(int(math.floor(v / 1.2)) for v in (x, y, z))
    return any((h[0] - x) ** 2 + (h[1] - y) ** 2 + (h[2] - z) ** 2 <= within ** 2
               for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)
               for h in heads.get((c[0] + dx, c[1] + dy, c[2] + dz), ()))


fixed = [c[:3] for c in GEO.STATIC_CAMERAS.get(mapname, [])]
FREE = D.FreeSpace.of(mapname)   # where players' heads have been in the saved matches map_free.py is made of
on_fixed = [p for p in moves if any(math.dist((p[2]["px"], p[2]["py"], p[2]["pz"]), c) < 0.3 for c in fixed)]
in_free = [p for p in moves if p not in on_fixed and FREE is not None and FREE.known((p[2]["px"], p[2]["py"], p[2]["pz"]))]
lost = [p for p in moves if p not in on_fixed and p not in in_free and not been(p[2]["px"], p[2]["py"], p[2]["pz"])]
far = sorted({(p[2]["px"], p[2]["py"], p[2]["pz"]) for p in lost})[:3]
check(f"play: the camera only ever stood where a player had been - in a cube of map_free.py ({len(in_free)}), or in this match "
      f"({len(moves) - len(on_fixed) - len(in_free) - len(lost)}; the saved match has {hiccups} hiccup(s), flown through in a "
      f"straight line) - or on one of the game's {len(fixed)} fixed cameras of this map ({len(on_fixed)})",
      len(lost) <= len(moves) * 0.001,
      f"{len(lost)} not, e.g. " + "; ".join(
          f"{at} - {min(math.dist(at, h) for cell in heads.values() for h in cell):.1f} m from where one had been" for at in far))


def forward(q):
    x, y, z, w = q["qx"], q["qy"], q["qz"], q["qw"]
    return (2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y))


# What the game would have drawn: in each of its frames the camera it was last given. From one frame to the next
# that camera should move a little every time while it is moving at all: a frame that got no new camera between two
# that did shows as a judder (the picture holds for a frame, then jumps twice as far).
shown = {}
for p in moves:
    shown[p[4]] = p
cuts, held, speeds, turns, steps, cam = 0, 0, [], [], [], None
for k in range(min(shown), max(shown) + 1) if shown else ():
    new = shown.get(k)
    if new is None:
        steps.append("none" if cam is not None else None)  # (this frame was given no camera)
        continue
    if cam is None or new[3] != cam[3] or new[0] - cam[0] > 0.5:
        steps.append(None)  # (the first of a stretch)
    else:
        step = math.dist((cam[2]["px"], cam[2]["py"], cam[2]["pz"]), (new[2]["px"], new[2]["py"], new[2]["pz"]))
        fa, fb = forward(cam[2]), forward(new[2])
        turn = math.degrees(math.acos(max(-1.0, min(1.0, sum(fa[i] * fb[i] for i in range(3))))))
        if step > 2.5 or turn > 25:
            cuts += 1
            steps.append(None)
        else:
            steps.append((step, turn))
    cam = new


def moving(s):
    return isinstance(s, tuple) and (s[0] > 0.01 or s[1] > 0.03)


# Frames that were given no camera while it was moving: those between two frames that were given one (at most a
# third of a second apart) in both of which it moved. (A camera that stands still is sent too, the same again.)
got = [i for i, s in enumerate(steps) if s != "none"]
for a, b in zip(got, got[1:]):
    if 1 < b - a <= 12 and moving(steps[a]) and moving(steps[b]):
        held += b - a - 1
turns = sorted(s[1] / GAME_FRAME for s in steps if moving(s))
speeds = sorted(s[0] / GAME_FRAME for s in steps if moving(s))
seconds = {int(p[0]) for p in moves}
if turns:
    share = held / (len(turns) + held)
    check(f"play: between cuts ({cuts} in {len(seconds)} s) the camera moves smoothly: it turns {turns[len(turns) // 2]:.0f} "
          f"degrees a second in the middle, {turns[int(len(turns) * 0.99)]:.0f} at most but for 1 % (it may: "
          f"{S.CAMERA_MAX_TURN:.0f}, twice that in the frame after one that got no new camera); it flies "
          f"{speeds[len(speeds) // 2]:.1f} m/s in the middle, {speeds[int(len(speeds) * 0.99)]:.1f} at most but for 1 %",
          turns[int(len(turns) * 0.99)] <= S.CAMERA_MAX_TURN * 2.2 and speeds[int(len(speeds) * 0.99)] <= 45.0)
    (note if share <= HELD_NOTE else lambda text: check(text, False))(
        f"of the {len(turns) + held} frames of the stand-in in which the camera was moving, {held} ({100 * share:.1f} %) got no "
        f"new camera (see HELD_NOTE: pictures of the real game do not show it)")
    # The sender takes the game's frame time from the moments its answers come: has it got it right? One request for
    # every frame it believes in (a second in the same frame is not sent).
    rate = sorted(sum(1 for p in moves if int(p[0]) == s) for s in seconds)
    check(f"play: the camera is sent once for every frame of the game ({rate[len(rate) // 2]} requests a second in the "
          f"middle, {rate[len(rate) // 4]} to {rate[-1]} but for the fewest quarter of the seconds; the stand-in draws "
          f"{FPS} frames a second)", 0.8 * FPS <= rate[len(rate) // 2] <= 1.25 * FPS and rate[len(rate) // 4] >= 0.55 * FPS)

# the settings file
if own_settings:
    gave = [p for p in posts if p[1] == "/camera_mode" and p[2].get("mode") == "follow" and let_go <= p[0] <= let_go + 7.5]
    held = [p for p in posts if p[1] == "/camera_transform" and let_go + 7.5 <= p[0] <= take_back]
    again = [p for p in posts if p[1] == "/camera_transform" and take_back <= p[0] <= take_back + 13.0]
    check(f'settings file says "game": the camera is given back to the game '
          f"{(gave[0][0] - let_go) if gave else -1:.1f} s later and not placed again while it says so",
          gave and not held and '"director" -> "game"' in text, str([p[1:3] for p in held[:2]]))
    check(f'settings file says "director" again: the camera is placed again {(again[0][0] - take_back) if again else -1:.1f} s later',
          again and '"game" -> "director"' in text)
else:
    print(f"SKIP the settings file: there is one already ({settings}) and it is left as it is")

# not in a match
lobby = [p for p in posts if p[3] == "lobby" and p[0] > len1 + 1.5]
check("not in a match: nothing is sent", not lobby, str([p[1:3] for p in lobby[:3]]))

# the celebration room
ui = [p for p in posts if p[3] == "2-room" and p[1] == "/ui_visibility"]
shots = []
for p in posts:
    if p[3] == "2-room" and p[1] == "/camera_transform":
        at = (p[2]["px"], p[2]["py"], p[2]["pz"])
        if not shots or shots[-1][1] != at:
            shots.append((p[0], at, p[2]["fovy"]))
wanted = [(s[1], s[3]) for s in S.ROOM_SHOTS]
while shots and shots[0][0] - room_at < 0.3 and math.dist(shots[0][1], wanted[0][0]) > 0.01:
    del shots[0]  # (the last cameras of the map, on their way when the players arrived: worked out from frames before)
check(f"celebration room: the game's overlay is switched off, {(ui[0][0] - room_at) if ui else -1:.1f} s after the players arrive",
      ui and ui[0][2] == {"enabled": False} and ui[0][0] - room_at < 2.0)
check(f"celebration room: the two room shots and nothing else - {[tuple(s[1]) for s in shots]}, the second "
      f"{(shots[1][0] - shots[0][0]) if len(shots) > 1 else -1:.1f} s after the first",
      len(shots) == 2 and all(math.dist(shots[i][1], wanted[i][0]) < 0.01 and abs(shots[i][2] - wanted[i][1]) < 0.01 for i in range(2))
      and 5.0 <= shots[1][0] - shots[0][0] <= 7.5, str(shots))

# Ctrl+C
check(f"Ctrl+C: the game is left in its own follow view with its overlay back (last requests: {[p[1:3] for p in posts[-2:]]})",
      any(p[1] == "/camera_mode" and p[2].get("mode") == "follow" for p in posts[-3:])
      and any(p[1] == "/ui_visibility" and p[2] == {"enabled": True} for p in posts[-3:])
      and Game.mode == "follow" and Game.overlay)
print("\nALL PASS" if ok else "\nFAILURES")
sys.exit(0 if ok else 1)
