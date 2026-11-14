# 2022 02 19  (2026 11 01: records every public echo_combat match at once, one Echo VR instance per match)
#
# How it works:
#   * The dispatcher polls MATCHES_URL for public echo_combat matches.
#   * Each match gets a "slot": its own copy of the game exe (echovr1.exe, echovr2.exe, ...) and its own
#     -httpport, launched with -lobbyid <session> so it spectates exactly that match. A slot's processes
#     are found by its unique exe name, so slots never touch each other or your own game (echovr.exe).
#   * A worker thread per slot captures http://127.0.0.1:<port>/session at FRAMERATE into
#     <WORK_DIR>/<SessionID>/<SessionID>.echoreplay. If the game crashes or drops out while the match is
#     still running, it is relaunched and the capture continues in the same file (a blank line marks the
#     gap). Once the match is over the capture is zipped into the replay folder.
import asyncio
import atexit
import ctypes
import glob
import gzip
import hashlib
import http.client
import json
import math
import os
import queue
import re
import select
import shutil
import socket
import subprocess
import sys
import threading
import time
import struct
import traceback
import zipfile
import zlib
from datetime import datetime, timedelta, timezone

import psutil
import requests

try:
    import deflate as _libdeflate  # optional (pip install deflate): the tighter deflate encoder used for saved replays
except ImportError:
    _libdeflate = None

try:
    import simpleobsws  # optional: only needed for the OBS / Twitch streaming part (formerly combat_stream_service.py)
except ImportError:
    simpleobsws = None

try:
    import camera_director  # decides what a spectator game shows during a match (see CAMERA)
except ImportError:
    camera_director = None

FRAMERATE = 30

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# Preferred replay location. If its drive isn't there (unplugged USB / missing E:),
# replays fall back to a Replays folder next to this script instead of failing.
REPLAY_ROOT = "E:/ECRanked/Replays"
FALLBACK_REPLAY_ROOT = os.path.join(SCRIPT_DIR, "Replays")
WORK_DIR = SCRIPT_DIR  # raw in-progress captures live in <WORK_DIR>/<SessionID>/

# --- Which matches to record ---------------------------------------------------------------
MATCHES_URL = "https://g.echovrce.com/status/matches"
MATCHES_POLL = 5                 # seconds between match list refreshes
RECORD_MODES = {"echo_combat"}   # only public lobbies of these modes are recorded
SKIP_STATUSES = {"post_match"}   # a match in one of these states is over

# --- Game instances ------------------------------------------------------------------------
GAME_DIR = r"C:\Program Files\Meta Horizon\Software\Software\pc-latest\ready-at-dawn-echo-arena\bin\win10"
SOURCE_EXE = "echovr.exe"        # every slot exe is kept an exact copy of this (re-copied when it changes)
MAX_INSTANCES = 4                # most matches recorded at the same time (the GUI's "Max spectator views")
MAX_VIEWS = 8                    # upper bound for that setting (slot exes echovr1.exe .. echovr8.exe)
SLOT_EXE_NAME = "echovr{}.exe"   # slot 1 -> echovr1.exe, slot 2 -> echovr2.exe, ...
BASE_PORT = 6722                 # first -httpport handed out; 6721 stays free for your own game / Spark
# Each slot also gets -lobbyid <match> -httpport <port>.
# -capturevp2, one of the exe's launch options next to -capture, was tried at the owner's wish on 2026-11-12 from
# 20:35 and taken out again within the hour. With it the game takes its picture from the settings file's
# "graphics_capture" section, not "graphics": that section said full screen, resolution scale 1.5 and MSAA 2, so the
# game covered the whole screen (the owner: "prevent the spectator going into full screen mode") and took 40-80 % of
# the graphics card's drawing with 2-3 processor cores, where the same evening without it it took about 32 % and
# 1-1.4 cores. The game has no option for a window (its exe and DLLs were searched for "-windowed": not there; it
# knows -fullscreen, -display, -adapter, -fullscreen_res, -syncinterval): it is in a window unless the section it
# reads says "fullscreen": true, and both sections now say false.
LAUNCH_ARGS = ["-spectatorstream", "echo_combat", "-noovr"]
# (never add -headless: it crashes Echo Combat)
# The game draws in step with the display (60 Hz on the card, 120 on the virtual display, 32 under remote desktop),
# so it drew up to 4 times the 30 frames a second the recording and the stream use. The owner asked (2026-11-14) to
# cap it at 30: the game's own -syncinterval N ("Specifies the VSYNC interval to use") draws a frame every N
# refreshes, so N = refresh / GAME_FPS_CAP, worked out from the display at each launch. A display already at or
# near the cap (45 Hz or less, e.g. remote desktop's 32) gets no option: N = 2 there would be 16 frames a second.
# What it cannot follow: the display changing under a running game (a remote desktop connecting mid match) keeps
# the N it was started with. Settings key "game_fps_cap" (0 = no cap).
# OFF by default since 2026-11-14 06:50: live (80141F6C) a game started at 120 Hz with N = 4, the owner's remote
# desktop reconnected 3 minutes in, the display became the session's (21-32 Hz), and the game drew 5-8 frames a
# second with N = 4 still in force - the recording fell to 16 frames a second. The owner connects often, so a cap
# fixed at launch is wrong here. (At 30 the replay also had 1.9 % repeated frames, 0.0 % uncapped.)
GAME_FPS_CAP = 0


def display_refresh_hz():
    """Refresh rate of the main display (Hz), or None."""
    if os.name != "nt":
        return None
    devmode = ctypes.create_string_buffer(220)                        # DEVMODEW
    ctypes.c_uint16.from_buffer(devmode, 68).value = 220              # dmSize
    if not ctypes.windll.user32.EnumDisplaySettingsW(None, -1, devmode):  # ENUM_CURRENT_SETTINGS
        return None
    hz = ctypes.c_uint32.from_buffer(devmode, 184).value              # dmDisplayFrequency
    return hz if hz > 1 else None                                     # 0 / 1 = "the hardware's default"


def fps_cap_args():
    """(launch options, note for the log) that hold the game to about GAME_FPS_CAP frames a second."""
    if not GAME_FPS_CAP:
        return [], "no frame-rate cap"
    hz = display_refresh_hz()
    if hz is None:
        return [], "no frame-rate cap (display refresh rate unknown)"
    if hz <= GAME_FPS_CAP * 1.5:
        return [], f"no frame-rate cap needed (display at {hz} Hz)"
    n = max(1, round(hz / GAME_FPS_CAP))
    return ["-syncinterval", str(n)], f"capped at {hz / n:.0f} frames a second (display {hz} Hz, -syncinterval {n})"
CRASH_REPORTER_EXE = "BsSndRpt64.exe"  # "Bugfinder" - appears when Echo VR has crashed
# One account must never be in the same match twice (it crashes the game), so matches where this account
# is playing are skipped. Its name is read from the Echo VR launcher's settings and from the games themselves.
LAUNCHER_SETTINGS = os.path.join(os.environ.get("LOCALAPPDATA", ""), "EchoVR_Launcher", "launcher.json")
OWN_NAMES = set()                # lower-case names of this account (filled in automatically)

# --- Timeouts / limits ---------------------------------------------------------------------
# Sized for a slower PC than the one this was tuned on (there: cold join ~80s, warm relaunch ~30s, level
# loads well under 30s). Tighter values make a slow PC look stalled and relaunch games that were just loading.
API_TIMEOUT = 5              # a hung game still accepts the socket but never answers, so never wait forever
STARTUP_HANG = 60            # a new game whose own log is still empty this long after launch has hung at start-up
                             # (seen when the GPU had no memory left for another game) - it's closed early
JOIN_TIMEOUT = 80            # how long a fresh launch gets to load and land in its match (games join one at a
                             # time, so a stuck join holds up the others for this long)
API_DOWN_GRACE = 120        # API unreachable this long (game still running) while the match is listed -> stalled.
                             # Spectators can hang at a combat round change; then a relaunch is the only way back.
                             # Kept generous: a relaunch costs 3-4 minutes of footage (cold join + match catch-up),
                             # and the log showed 60s killing games that may have only been loading a round.
# All instances share one account, and when one instance's match ends another instance's API can drop at that moment
# while its own match carries on (the log: all 14 outages of 37s+ began within 9s of the other slot's match ending).
# Those games never recover, so don't wait out API_DOWN_GRACE: relaunch once the outage has lasted KICK_CONFIRM seconds
# (a slot's own match end shows up in the match list within ~9s, and that must win) and began within KICK_WINDOW
# seconds of another slot's match ending.
KICK_CONFIRM = 10
KICK_WINDOW = 15
# Why that happens (game + server logs, 2026-11-11): a game whose match has ended queues again by itself, the matchmaker
# puts it into the match another slot is recording, and the server then drops that slot's game (one account can't be in
# a match twice). The finished game is in that match and working, so it takes the recording over instead of being
# closed (see Dispatcher.jumped_into) - a gap of a few seconds instead of the ~35-60s a relaunch costs.
TAKEOVER_CONFIRM = 3         # the dropped game's API must have been down this long before its recording is handed over
TAKEOVER_WAIT = 15           # the finished game is kept this much longer than POST_MATCH_HOLD while a hand-over is pending
DISCONNECT_LOG_LINE = b"disconnecting matchmaker"  # in the game's own log: its connection is gone (see capture())
NO_MATCH_GRACE = 45          # 404 this long while the match is still listed -> dropped out (shorter 404s are blips)
STALE_TIMEOUT = 120          # identical /session responses for this long means the game is frozen
MAX_ATTEMPTS = 4             # launches per match: the first join plus relaunches after crashes / drop-outs
RETRY_DELAY = 30             # wait this long before trying a match again after a failed join
POST_MATCH_HOLD = 20         # while other matches are running, a finished match's game is kept open this long in
                             # case it joins one of them (its end screens are over by then); otherwise closed at once
# Stopping that from happening at all (2026-11-12): the finished game leaves its match by itself 25 s after the players
# reach the celebration room (22 replays: 23.0-25.9 s, the room is only ever shown once, at the end) and is in the next
# match within a second - too fast to close it afterwards. So while another slot is recording or joining a match, a
# game is closed once its players have been in the room this long: it never queues again, and the other slot's game
# is left alone. Costs the last seconds of that match's end screens. 0 = never close early.
ROOM_CLOSE_AFTER = 20
EARLY_CLOSE = "match over, game closed in the celebration room so it can't rejoin a match being recorded"
RELAUNCH_DELAY = 20          # after a capture breaks mid-match, wait this long before relaunching into it, so the
                             # server has dropped the old game first (one account in one match twice crashes)
FORGET_AFTER = 30 * 60       # remember finished matches this long after they leave the list (no double recordings)
KICKS_BEFORE_LIMIT = 2       # drop-outs while another instance starts up, before one fewer instance is allowed
CONCURRENT_JOIN_FAILS = 3    # failed joins while another instance runs (and none ever worked) before limiting
PRINT_EVERY = FRAMERATE * 15  # progress line every 15s per slot
# Read-ahead (Slot.get_session_paced): used while one /session answer takes longer than a frame time
PIPE_ENTER = 0.9 / FRAMERATE     # smoothed answer time above this switches it on
PIPE_QUICK = 0.002               # an answer read this fast was already waiting: the game answered within a frame time
PIPE_LEAVE_AFTER = FRAMERATE * 5  # this many such answers in a row switch it off again
PIPE_GAP_MAX = 0.1               # requests are never spaced further apart than this (a game below 10 fps)
STATUS_EVERY = 60            # overall status line

# --- OBS / Twitch streaming (merged from combat_stream_service.py) ---------------------------
# While any spectator view is in a match, OBS's capture source is pointed at that view's window and the
# stream is started; it stops OBS_STOP_DELAY seconds after the last view leaves its match. Needs the
# simpleobsws package and OBS running with obs-websocket; without either it is skipped (recording is unaffected).
OBS_ENABLED = True               # settings file key "obs_stream"
OBS_PORT = "4455"                # settings file key "obs_port"
# How finished replays are zipped (settings file key "replay_compression"):
#   "libdeflate" - the default: standard deflate (so Spark's viewer, repair code that inflates the raw stream and every
#               other zip tool read it) packed with libdeflate level 12: 13% smaller than zlib 6 (measured: 10.27 ->
#               8.89 MB), ~20 s of CPU per match on the saving thread. Needs `pip install deflate`; without it, or on
#               any error, it falls back to "deflate" so a match is never lost.
#   "deflate" - zlib level 6, what the replays were always written with (fast, 13% bigger).
#   "bzip2"   - 37% smaller, but only Python-style zip readers open it - NOT Spark - and the ECRanked reader parses
#               it ~2.5x slower.
#   "lzma"    - 31% smaller, reads almost as fast as deflate, but also not readable by Spark.
REPLAY_COMPRESSION = "libdeflate"
OBS_PASSWORD = os.environ.get("OBS_PASSWORD")  # None = obs-websocket authentication is off
OBS_CAPTURE_SOURCE = "Game Capture"  # OBS Window/Game Capture source that is pointed at the active view
OBS_POLL = 5                     # seconds between checks
OBS_STOP_DELAY = 10              # keep streaming this long after the last match's game has closed (was 90: a blank picture)
OBS_JOIN_HOLD = 120              # ...but while another view is loading into its match, hold the stream up to this long
OBS_SWITCH_PLAYERS = 3           # a running match is left for another view's only if that has this many more players
OBS_SWITCH_POLLS = 6             # ... for this many checks in a row (OBS_POLL seconds apart)
OBS_SWITCH_EVERY = 180           # ... and at most this often (seconds)
MUTE_DESKTOP_AUDIO = True        # mute OBS Desktop Audio so only the game's own audio is streamed
TWITCH_STREAM_KEY = os.environ.get("TWITCH_STREAM_KEY")  # None = keep whatever service/key OBS already has
TWITCH_SERVER = "auto"

# --- On-screen errors ---------------------------------------------------------------------------
# While a game is NOT in a match (launching / joining / grey menu) its window is read every SCREEN_CHECK_EVERY seconds
# (screen_text.ps1: PrintWindow + Windows OCR). If it shows an ERROR such as "Server shutdown", "lobby invalid ... match
# not found", "Server connection failed", "Matchmaker is Unavailable" or
# "Disconnected from server due to timeout", the game is force closed.
SCREEN_ERRORS_ENABLED = True     # settings file key "screen_errors"
SCREEN_CHECK_EVERY = 5
# Menu messages that mean the game can't recover: force close it (OCR text, so spacing is matched loosely)
SCREEN_ERROR_RE = re.compile(r"shut\s*-?\s*down|shutting\s*down"          # Server shutdown
                             r"|lobby\s*invalid|failed\s*to\s*join"        # lobby invalid / failed to join match
                             r"|server\s*does\s*not\s*exist|match\s*not\s*found"
                             r"|connection\s*failed"                        # Server connection failed
                             r"|(matchmaker|service)\W*(is\W*)?unavailable"  # Matchmaker / Service is Unavailable
                             r"|disconnected\s*from\s*server|due\s*to\s*timeout", re.I)  # Disconnected from server due to timeout
SCREEN_SCRIPT = os.path.join(SCRIPT_DIR, "screen_text.ps1")

# --- Camera -----------------------------------------------------------------------------------------
# Who decides what a spectator game shows (settings file key "camera"):
#   "director" - the recorder: with the players in their war rooms before a match and between rounds, all through
#                play (camera_director.py: trails the player worth watching) and in the celebration room
#   "room"     - the game's own camera during the match, the recorder only in the celebration room
#   "game"     - the game's own camera always (what it was before 2026-11-12)
# How: the game's own API on each game's -httpport. POST /camera_mode {"mode": "api"} hands the camera over and POST
# /camera_transform {px py pz qx qy qz qw fovy} places it (keys read from the exe's strings next to the routes at
# 0x16e3f6c; fovy = vertical field of view in radians - smaller zooms in, and left out the picture is an extreme zoom;
# axes x left, y up, z forward, checked by reading the camera back from /session). {"mode": "follow", "num": n} is the
# game's own third-person view of a player. Once set, the game never takes the camera back by itself.
CAMERA = "director"
# Parts of that which can be switched off one by one (the "Spectator camera" check list in the window; settings file
# keys "camera_room", "camera_fixed", "camera_war_rooms", "camera_war_own", "camera_behind"). All of it is read again
# every few seconds while recording.
CAMERA_ROOM = True        # the celebration room shots (off: with "director" the game's follow view there)
CAMERA_FIXED = True       # the director may use the game's own fixed cameras (a crowd fighting in one place)
CAMERA_WAR_ROOMS = True   # with "director": the camera goes to the players in the war rooms (off: it stays in the map)
CAMERA_WAR_OWN = True     # ... and there it is the recorder's own, standing still and holding the room's players (off:
                          # the game's follow view of one player, as it was until 2026-11-13 - "it randomly went to
                          # the side")
CAMERA_BEHIND = True      # with "director": the camera stands behind its player where players have been (off: only on
                          # the player's own path, as it was until 2026-11-13)
CAMERA_PARTS = (("camera_room", "CAMERA_ROOM"), ("camera_fixed", "CAMERA_FIXED"), ("camera_war_rooms", "CAMERA_WAR_ROOMS"),
                ("camera_war_own", "CAMERA_WAR_OWN"), ("camera_behind", "CAMERA_BEHIND"))

# Celebration room. When a match ends the players are moved there (the same place on all four maps, ~190 m from the
# map) for ~25 s. The game's own camera only goes along when it happened to be following a player (5 of 8 matches
# checked 2026-11-12; otherwise it stayed on an empty view of the map). These shots are shown instead, each from its
# start time (seconds after the players arrive) until the next: (start, camera position, point looked at, fovy).
# The scoreboard is about 3.75 m wide, centred near (188.0, -11.3, 44.6) (measured from two camera distances, live
# matches DA30EC39 / 31267DE8).
ROOM_BOX = ((176.0, 198.0), (-19.0, -5.0), (12.0, 50.0))  # x, y, z range the players stand in (8 replays, 4 maps)
# Once the shots are on, players anywhere within ROOM_NEAR of the room's middle still count as in it: they fly about
# (live match E7F3D560, two players: one left the box above after 8 s and the scores shot was given up for the game's
# follow view of a wall). The war rooms are 230 m and 380 m from here, the maps 190 m.
ROOM_CENTRE = (187.0, -12.0, 31.0)
ROOM_NEAR = 45.0
ROOM_SHOTS = [
    (0.0, (187.7, -10.5, 33.0), (188.0, -11.5, 44.6), 0.8),   # the players in front of the scoreboard
    # The scores, close enough to read. From above the players' heads (they stand at y -14.5 .. -10.8 and a camera
    # at their height had a player's back filling the picture, live match E1103AC0), and aimed above the board's
    # centre so the board sits below the game's own "... TEAM WINNER" banner in the upper middle of the screen.
    # (Seen live, match 9F0780D5: board fully readable, nothing in front of it. On payload maps the banner stays
    # up for the whole time in the room - match 05B26B01 - so the board must stay below it; aimed a little to the
    # board's right so the board is clear of the minimap in the lower right corner.)
    (6.0, (188.0, -8.3, 36.5), (187.4, -10.6, 44.6), 0.55),
]
ROOM_HIDE_UI = True                  # switch the game's overlay (the winner banner, team lists, minimap) off in the
                                     # room and on again after it: the scoreboard is part of the room, not the overlay
ROOM_CHECK_EVERY = FRAMERATE // 2    # frames between looks for the celebration room by ROOM_CLOSE_AFTER
ROOM_MIN_PLAY = 30                   # seconds of this match recorded before the room is looked for
ROOM_REPOST = 2.0                    # a camera that stands still is sent again this often
ROOM_LEFT_AFTER = 2.0                # seconds without the players in the room before the room shots are given up
ROOM_AGAIN_AFTER = 90.0              # ... and they are not started again sooner than this after that

# War rooms: where each team waits before the match and between rounds (and its dead until they are back) - two
# fixed places far from every map, orange near (-151, -10, 200), blue near (200, -10, -199) (12 replays, 22,800
# samples). While everybody is there the map is empty, and the game's own camera was with the players only about
# half of that time (53 % of 6,265 samples). The camera is given to the game's follow view then: it is with a
# player, in the room, and is moved on to the next player every FOLLOW_SWITCH seconds.
MAP_RADIUS = 150.0                   # players nearer the map's origin than this are in the map (Dyson reaches 135 m;
                                     # the war rooms are ~250 and ~280 m away, the celebration room 193 m)
WAIT_AFTER = 0.4                     # seconds everybody must have been out of the map before the camera goes to them
FOLLOW_SWITCH = 12.0
FOLLOW_AFTER = 1.0                   # seconds the director must have had nothing to show in play before the game's
                                     # follow view takes over (the camera stands still meanwhile; a round begins with
                                     # the follow view anyway: it comes from the war rooms)
FOLLOW_MIN = 2.5                     # ... and seconds that view then stays at least: no flicking there and back
FOLLOW_ASTRAY = 15.0                 # metres from every player there is at which the follow view is with nobody (it was
FOLLOW_SETTLE = 0.5                  # given a player that is not there) - after this many seconds it is given the next
                                     # (the game's camera is with the player asked for within 0.4 s; 1.0 until
                                     # 2026-11-13, when the owner marked that second "This appears to be out of bounds")

# Sending the camera (CameraLink). The game answers a request one to two of its frames after it arrives, so one
# request at a time reached it on every second frame only: live, a game drawing 32 frames a second took a new camera
# 16 times a second and the picture juddered (E7F3D560, 2026-11-12). So requests go out on several connections, two
# for every frame of the game, each worked out for the frame it will be used in.
CAMERA_TICK_EVERY = 1                # frames between camera ticks (each parses the frame: ~0.5 ms)
CAMERA_CONNECTIONS = 6               # connections the camera is sent on in turn
CAMERA_EASE = 0.15                   # seconds over which a correction to where the camera should be is taken up
CAMERA_TURN = 0.4                    # seconds the camera takes to turn towards what it should look at (smooth turns)
CAMERA_MAX_TURN = 80.0               # ... and the most it turns, degrees a second (the game's own camera: p99 154-188)
CAMERA_DEAD = 8.0                    # degrees off the middle of the picture within which it does not turn at all: no
                                     # quick side to side ("for the camera operator, prevent quick side to side motions")
CAMERA_MAX_PITCH = 75.0              # degrees up or down the camera looks at most: straight up or down a level camera
                                     # has no left and the picture would spin (what it looks at is then 15 degrees off
                                     # the middle of a picture 60 degrees high)
CAMERA_SNAP = 3.0                    # metres between where the camera is and where it should be from which it is put
                                     # there at once instead of moved there (through whatever lies between)
CAMERA_RUN_ON = 0.12                 # seconds the camera goes on as it was moving after the last frame it was worked
                                     # out from (a frame is ~33 ms old when it is used; in a stall the camera stops)
CAMERA_ZOOM_TAU = 1.0                # the same for zooming
CAMERA_TIMEOUT = 2.0                 # a camera request that has no answer after this long has failed
CAMERA_MAX_FAILS = 8                 # failed camera requests in a row (a second apart or more) before it is left
                                     # alone for this game

DEFAULT_TIMINGS = {"JOIN_TIMEOUT": JOIN_TIMEOUT, "STARTUP_HANG": STARTUP_HANG, "API_DOWN_GRACE": API_DOWN_GRACE,
                   "NO_MATCH_GRACE": NO_MATCH_GRACE, "STALE_TIMEOUT": STALE_TIMEOUT,
                   "RELAUNCH_DELAY": RELAUNCH_DELAY, "RETRY_DELAY": RETRY_DELAY,
                   "POST_MATCH_HOLD": POST_MATCH_HOLD, "ROOM_CLOSE_AFTER": ROOM_CLOSE_AFTER}  # the values written above

MAP_FOLDERS = {
    "mpl_arena_a": "arena",
    "mpl_combat_dyson": "dyson",
    "mpl_combat_combustion": "combustion",
    "mpl_combat_fission": "fission",
    "mpl_combat_gauss": "surge",
}
SESSION_DIR_RE = re.compile(r"^[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}$", re.I)
SESSION_ID_RE = re.compile(rb'"sessionid"\s*:\s*"([0-9A-Fa-f-]{36})"')
TIME_FMT = "%Y-%m-%d %H-%M-%S"
# Frames are stored byte-for-byte as the game sent them. The old text-mode writer turned "\n" into the
# platform line ending, so keep doing that for compatibility with existing replay readers.
NEWLINE = os.linesep.encode()

LOG_FILE = os.path.join(SCRIPT_DIR, "APICapture.log")  # every log line is also appended here (None = off)
# Folders / options changed in the GUI are saved here and override the defaults above (GUI and console alike)
SETTINGS_FILE = os.path.join(SCRIPT_DIR, "APICapture.settings.json")
LOG_LISTENERS = []             # functions called with every log line (the GUI uses this)
STATS = {"saved": 0, "save_failed": 0, "last_saved": None}

_logLock = threading.Lock()
_logOpen = [None, None]        # the log file as it is kept open, and which file that is (see log())
_statsLock = threading.Lock()
stopEvent = threading.Event()  # set by Ctrl+C / the GUI's Stop: workers stop capturing and save what they have


_logQueue = queue.Queue()     # lines for the log file, written by _log_writer (see log())
_logWriter = [None]           # the writer thread, started at the first line


def _log_write(path, text):
    """Append to the log file `path` (None = no file), keeping it open (called with _logLock held)."""
    if path:
        try:
            if _logOpen[0] is None or _logOpen[1] != path:
                if _logOpen[0] is not None:
                    _logOpen[0].close()
                _logOpen[0], _logOpen[1] = open(path, "a", encoding="utf-8"), path
            _logOpen[0].write(text)
            _logOpen[0].flush()
        except OSError:
            try:
                if _logOpen[0] is not None:
                    _logOpen[0].close()
            except OSError:
                pass
            _logOpen[0] = None  # (opened again at the next line)
    elif _logOpen[0] is not None:
        try:
            _logOpen[0].close()
        except OSError:
            pass
        _logOpen[0] = None


def _log_take(first):
    """[(path, text)] from `first` and whatever else is queued, lines for the same file joined into one write."""
    items, n = [list(first)], 1
    while True:
        try:
            path, text = _logQueue.get_nowait()
        except queue.Empty:
            return items, n
        n += 1
        if path == items[-1][0]:
            items[-1][1] += text
        else:
            items.append([path, text])


def _log_writer():
    while True:
        items, n = _log_take(_logQueue.get())  # whatever piled up while the share was slow goes in one write
        try:
            with _logLock:
                for path, text in items:
                    _log_write(path, text)
        finally:
            for _ in range(n):
                _logQueue.task_done()


def log_flush(timeout=10.0):
    """Wait (up to `timeout` s) until every line logged so far is in the log file. True if it is."""
    end = time.time() + timeout
    while _logQueue.unfinished_tasks:
        if time.time() > end:
            return False
        if _logWriter[0] is None or not _logWriter[0].is_alive():  # nobody to write them: do it here
            try:
                items, n = _log_take(_logQueue.get_nowait())
            except queue.Empty:
                continue
            with _logLock:
                for path, text in items:
                    _log_write(path, text)
            for _ in range(n):
                _logQueue.task_done()
        else:
            time.sleep(0.01)
    return True


atexit.register(log_flush, 5.0)


def log(msg):
    now = datetime.now()
    line = f"[{now.strftime('%H:%M:%S')}] {msg}"
    # print() must never stop a log line: a windowed .exe launched from a terminal inherits that terminal's
    # stdout, and once the terminal closes every print raises. On 2026-11-09 11:57 that silently killed the capture
    # thread and the match-list thread, and every later Start died at its first log line.
    try:
        print(line, flush=True)
    except Exception:
        pass
    # The log file is written by a thread of its own. The recorder runs from a network share: opening a file there
    # took 50 ms to 4.7 s a quarter of the time (2026-11-13), so the file was kept open - and still, on 2026-11-14,
    # 18 of the 21 seconds in which a match (CAFCFAEF) recorded fewer than 28 frames (down to 1-12) had a log line
    # within a second of them (24 % by chance): the capture thread's own progress line every 450 frames, written
    # under the log lock, waited on the share. Now no thread that logs ever waits for the file.
    _logQueue.put((LOG_FILE, f"{now:%Y-%m-%d} {line}\n"))
    if _logWriter[0] is None:
        with _logLock:
            if _logWriter[0] is None:
                _logWriter[0] = threading.Thread(target=_log_writer, daemon=True, name="log-writer")
                _logWriter[0].start()
    for listener in LOG_LISTENERS:
        try:
            listener(line)
        except Exception:
            pass


def log_error(context):
    """Log the exception being handled, traceback included (so it also shows up in the GUI)."""
    log(f"ERROR {context}:\n{traceback.format_exc().rstrip()}")


# Restart / recovery timings editable in the GUI ("Restart times..."), saved under "timings" in the settings file.
# (constant name, label, explanation, minimum seconds)
TIMING_SETTINGS = [
    ("JOIN_TIMEOUT", "Join timeout", "A fresh launch gets this long to load and land in its match, then it is restarted", 30),
    ("STARTUP_HANG", "Start-up hang", "Game whose own log is still empty this long after launch is closed and restarted", 15),
    ("API_DOWN_GRACE", "API down grace", "Game alive but its API unreachable this long -> stalled, restarted", 30),
    ("NO_MATCH_GRACE", "Dropped-out grace", "Game reports no match this long while the match is listed -> restarted", 10),
    ("STALE_TIMEOUT", "Frozen-game timeout", "Identical /session data this long means the game is frozen -> restarted", 30),
    ("RELAUNCH_DELAY", "Relaunch delay", "Wait before relaunching into a match whose capture broke (server must drop the old game)", 5),
    ("RETRY_DELAY", "Retry delay", "Wait before trying a match again after a failed join", 5),
    ("POST_MATCH_HOLD", "Next-match wait", "While other matches are running, keep a finished match's game (already past its end screens) open this long in case it joins one of them; 0 = always close at once", 0),
    ("ROOM_CLOSE_AFTER", "End-screen time", "While another view is recording, close a finished match's game after this long in the celebration room, before it can rejoin and knock that view out (the game leaves by itself at 25 s, so keep it below ~22); 0 = never close early", 0),
]


def timing_defaults():
    return {name: DEFAULT_TIMINGS[name] for name, *_ in TIMING_SETTINGS}


def apply_timings(values):
    """Set the timing constants from a {name: seconds} dict; unknown names / bad values are ignored."""
    g = globals()
    for name, _label, _tip, minimum in TIMING_SETTINGS:
        if name in values:
            try:
                g[name] = max(minimum, int(values[name]))
            except (TypeError, ValueError):
                pass


# --- Secrets (OBS password, stream key) ---------------------------------------------------------
# Entered in the GUI ("OBS settings...") and stored in the settings file ENCRYPTED with Windows DPAPI: only this
# Windows user on this PC can decrypt them, and the GUI never shows them back. The environment variables
# OBS_PASSWORD / TWITCH_STREAM_KEY still work as a fallback when nothing is stored.
SECRET_SETTINGS = {"OBS_PASSWORD": "obs_password_enc", "TWITCH_STREAM_KEY": "twitch_key_enc"}


def _dpapi(data, protect):
    """CryptProtectData / CryptUnprotectData on bytes. Raises OSError when Windows refuses (wrong user / PC)."""
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buf = ctypes.create_string_buffer(data, len(data))
    inBlob = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    outBlob = BLOB()
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(inBlob), "APICapture", None, None, None, 0, ctypes.byref(outBlob))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(inBlob), None, None, None, None, 0, ctypes.byref(outBlob))
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(outBlob.pbData, outBlob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(outBlob.pbData, ctypes.c_void_p))


def protect_secret(text):
    """Encrypt text for this Windows user; returns base64 text that is safe to keep in the settings file."""
    import base64
    return base64.b64encode(_dpapi(text.encode("utf-8"), True)).decode("ascii")


def unprotect_secret(blob):
    """The text behind protect_secret()'s output, or None if it can't be decrypted (another user / another PC)."""
    import base64
    try:
        return _dpapi(base64.b64decode(blob), False).decode("utf-8")
    except (OSError, ValueError):
        return None


def set_secret(name, value):
    """Store (or, with an empty value, remove) one of SECRET_SETTINGS and apply it immediately."""
    key = SECRET_SETTINGS[name]
    if value:
        save_settings(**{key: protect_secret(value)})
        globals()[name] = value
    else:
        save_settings(**{key: None})
        globals()[name] = os.environ.get(name)  # back to the environment-variable fallback, if any


def secret_is_stored(name):
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return bool(json.load(f).get(SECRET_SETTINGS[name]))
    except (OSError, ValueError, AttributeError):
        return False


def load_settings():
    """Apply the settings saved by the GUI (game folder, replay folder, max games) over the defaults."""
    global GAME_DIR, REPLAY_ROOT, MAX_INSTANCES, OBS_ENABLED, OBS_PORT, SCREEN_ERRORS_ENABLED, REPLAY_COMPRESSION
    global CAMERA, STREAM_GAME_SIZE, GAME_FPS_CAP
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            settings = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(settings, dict):
        return {}
    GAME_DIR = settings.get("game_dir") or GAME_DIR
    REPLAY_ROOT = settings.get("replay_dir") or REPLAY_ROOT
    OBS_ENABLED = bool(settings.get("obs_stream", OBS_ENABLED))
    OBS_PORT = str(settings.get("obs_port") or OBS_PORT)
    if isinstance(settings.get("stream_game_size"), bool):
        STREAM_GAME_SIZE = settings["stream_game_size"]
    if isinstance(settings.get("game_fps_cap"), (int, float)) and not isinstance(settings.get("game_fps_cap"), bool):
        GAME_FPS_CAP = max(0, int(settings["game_fps_cap"]))
    SCREEN_ERRORS_ENABLED = bool(settings.get("screen_errors", SCREEN_ERRORS_ENABLED))
    CAMERA = settings.get("camera") if settings.get("camera") in ("director", "room", "game") else CAMERA
    for key, name in CAMERA_PARTS:
        if isinstance(settings.get(key), bool):
            globals()[name] = settings[key]
    method = str(settings.get("replay_compression", REPLAY_COMPRESSION)).lower()
    REPLAY_COMPRESSION = method if method in ("libdeflate", "deflate", "bzip2", "lzma") else "deflate"
    if isinstance(settings.get("timings"), dict):
        apply_timings(settings["timings"])
    for name, key in SECRET_SETTINGS.items():  # OBS password / stream key saved from the GUI (decrypted here only)
        if settings.get(key):
            value = unprotect_secret(settings[key])
            if value:
                globals()[name] = value
    try:
        MAX_INSTANCES = max(1, int(settings.get("max_instances", MAX_INSTANCES)))
    except (TypeError, ValueError):
        pass
    return settings


def save_settings(**changes):
    settings = {}
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            settings = json.load(f)
    except (OSError, ValueError):
        pass
    if not isinstance(settings, dict):
        settings = {}
    settings.update(changes)
    try:
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
        os.replace(tmp, SETTINGS_FILE)
    except OSError as e:
        log(f"Could not save settings to {SETTINGS_FILE}: {e}")


def learn_own_name(name):
    if name and name.lower() not in OWN_NAMES:
        OWN_NAMES.add(name.lower())
        log(f"Matches where '{name}' (this account) is playing will be skipped")


_instanceLock = None


def claim_single_instance():
    """Only one capture may run per game install: a second copy would send the same account into the same
    matches, and one account in one match twice crashes the game. False if another copy is running."""
    global _instanceLock
    if _instanceLock is not None or os.name != "nt":
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    tag = hashlib.sha1(os.path.normcase(os.path.abspath(GAME_DIR)).encode()).hexdigest()[:16]
    handle = kernel32.CreateMutexW(None, False, f"Local\\ECRankedAPICapture-{tag}")
    if not handle:
        return True  # can't tell - don't block recording
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return False
    _instanceLock = handle  # held until this process exits
    return True


def session_id_of(body):
    m = SESSION_ID_RE.search(body or b"")
    return m.group(1).decode().upper() if m else None


def parse_time(text):
    """'2026-11-01T18:22:13.239040833Z' -> aware datetime (works on any Python 3 version)."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?", text or "")
    if not m:
        return None
    t = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    return t + timedelta(seconds=float(m.group(2))) if m.group(2) else t


def find_processes(process_name):
    name = process_name.lower()
    procs = []
    for proc in psutil.process_iter(["name"]):
        if (proc.info["name"] or "").lower() == name:
            procs.append(proc)
    return procs


def kill_processes(procs, who):
    for proc in procs:
        try:
            proc.kill()
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    gone, alive = psutil.wait_procs(procs, timeout=15)
    for proc in alive:
        log(f"{who} process {proc.pid} survived kill, forcing with taskkill")
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)


def port_in_use(port):
    """True if something is already listening on 127.0.0.1:<port>."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


_portLock = threading.Lock()
_claimedPorts = set()
# One game joins at a time: two games of the same account logging in / asking for their lobbies in the same
# moment both get logged out by the server and quit (seen live). Joining one after the other works.
_joinLock = threading.Lock()
JOIN_GAP = 15                    # seconds between one game asking for its lobby and the next game starting


class JoinTurn:
    """A slot's turn to start a game (see _joinLock). The turn is passed on JOIN_GAP seconds after the game
    asked for its lobby (a line in its own log) or got into its match - or at once if the join failed."""

    def __init__(self):
        self._lock = threading.Lock()
        self.held = False

    def take(self):
        while not _joinLock.acquire(timeout=1):
            if stopEvent.is_set():
                return False
        self.held = True
        return True

    def pass_on(self, after=0):
        with self._lock:
            if not self.held:
                return
            self.held = False
        if after > 0:
            timer = threading.Timer(after, _joinLock.release)
            timer.daemon = True
            timer.start()
        else:
            _joinLock.release()


def claim_port(current=None):
    """A free -httpport: never one another slot holds, never one something else is listening on."""
    with _portLock:
        _claimedPorts.discard(current)
        for port in range(BASE_PORT, BASE_PORT + 1000):
            if port not in _claimedPorts and not port_in_use(port):
                _claimedPorts.add(port)
                return port
    raise RuntimeError(f"no free port between {BASE_PORT} and {BASE_PORT + 999}")


_copyWarned = set()


def ensure_exe(exe):
    """Keep GAME_DIR/<exe> an exact copy of SOURCE_EXE, re-copying it when the game was updated.
    Returns False only if there is no copy to launch at all."""
    src = os.path.join(GAME_DIR, SOURCE_EXE)
    dst = os.path.join(GAME_DIR, exe)
    try:
        s = os.stat(src)
    except OSError as e:
        log(f"Cannot read {src}: {e}")
        return os.path.isfile(dst)
    try:
        d = os.stat(dst)
        if d.st_size == s.st_size and abs(d.st_mtime - s.st_mtime) < 2:
            _copyWarned.discard(exe)
            return True
        what = "out of date"
    except OSError:
        what = "missing"
    try:
        shutil.copy2(src, dst)
        log(f"{exe} was {what}, copied it from {SOURCE_EXE}")
        _copyWarned.discard(exe)
        return True
    except OSError as e:
        if exe not in _copyWarned:
            _copyWarned.add(exe)
            log(f"Could not write {dst} ({e}). Copy {SOURCE_EXE} to {exe} yourself, "
                f"or run this script as administrator.")
        return what == "out of date"  # a stale copy may still work; a missing one can't launch


# =============================================================================
# Match list (shared between the dispatcher and the workers)
# =============================================================================

class MatchList:
    def __init__(self):
        self.lock = threading.Lock()
        self.matches = {}      # SessionID -> label from MATCHES_URL
        self.updated = 0.0     # time of the last successful fetch

    def refresh(self):
        r = requests.get(MATCHES_URL, timeout=10)
        r.raise_for_status()
        matches = {}
        for label in r.json().get("labels") or []:
            if label.get("lobby_type") != "public" or label.get("mode") not in RECORD_MODES:
                continue
            sid = (label.get("id") or "").split(".")[0].upper()  # "<uuid>.nakama2_us-east"
            if SESSION_DIR_RE.match(sid):
                matches[sid] = label
        with self.lock:
            self.matches = matches
            self.updated = time.time()
        return matches

    def fresh(self):
        return time.time() - self.updated <= MATCHES_POLL * 6

    def snapshot(self):
        """([dict per listed match], time of the last successful fetch) - for the GUI."""
        with self.lock:
            return [dict(sid=sid, level=label.get("level") or "", status=label.get("game_status") or "",
                         players=label.get("player_count") or 0, created=parse_time(label.get("created_at")))
                    for sid, label in self.matches.items()], self.updated

    def is_over(self, sid):
        """True only when an up-to-date list says the match is gone or finished.
        (If the list can't be fetched, matches are assumed to still be running.)"""
        with self.lock:
            if not self.fresh():
                return False
            label = self.matches.get(sid)
        return label is None or label.get("game_status") in SKIP_STATUSES


matchList = MatchList()


# =============================================================================
# One game instance
# =============================================================================

class SessionResponse:
    """What get_session returns: only the parts of an API reply the capture needs."""
    __slots__ = ("status_code", "content")

    def __init__(self, status_code, content):
        self.status_code = status_code
        self.content = content


class Slot:
    def __init__(self, index, exe):
        self.index = index
        self.exe = exe
        self.port = None                # this slot's -httpport, so its API is only ever its own game
        self.http = None                # http.client connection to the game's API: reused for every frame, and
                                        # about 5x less CPU per request than requests.Session (measured: ~130 vs ~720 us)
        self.sessionId = None           # match this slot is busy with, None when free (changed under Dispatcher.lock)
        self.inMatch = False            # its game has landed in that match (changed under Dispatcher.lock)
        self.lastLaunch = 0.0
        self.popen = None
        self.games = {}                 # pid -> create time of this slot's game processes since the last kill
        self.track = None               # match being recorded right now (for the GUI)
        self.framesTotal = 0            # frames this slot has captured since the start
        self.lastScreenCheck = 0.0      # when the game window's text was last read (screen_error)
        self.blackWarned = False
        self.blackReads = 0
        self.lastReadFailLog = 0.0
        self.status = "idle"            # what the slot is doing, for the GUI
        self.statusSince = time.time()
        # Read-ahead (see get_session_paced): two more connections, used only while the API answers too slowly
        self.apiLatency = 0.0           # smoothed time one /session answer takes (0 = not measured yet)
        self.pipe = []                  # the two read-ahead connections ([] = read-ahead off)
        self.pipePort = None
        self.pipePending = None         # index in self.pipe of the connection whose answer is still to be read
        self.pipeQuick = 0              # answers in a row that were already waiting (the game is fast again)
        self.pipeSent = 0.0             # when the last read-ahead request went out
        self.pipeGap = 0.0              # least time between two read-ahead requests (grows when frames repeat)
        self.pipeLast = None            # the last frame read ahead, to notice a repeat
        self.pipeLogged = False
        # Camera (see room_camera_tick)
        self.cam = None                 # CameraLink: the thread that sends this game its camera
        self.camTaken = False           # the game has taken a camera request from us: its camera is ours from then on
        self.camOff = False             # the camera code failed for this game: it is left alone
        self.camSeen = False            # the log has said that the game's camera is where it was put
        self.camOffSince = None         # since when the game's camera is not where it was put
        self.camAskAt = 0.0             # when it was last handed over again because of that
        self.director = None            # camera_director.Director of this game (False = it failed: not used again)
        self.roomSince = None           # when the players of the match being recorded reached the celebration room
        self.roomGone = None            # since when the players are not in the room any more (ROOM_LEFT_AFTER)
        self.roomLeftAt = 0.0           # when the room shots were last given up (ROOM_AGAIN_AFTER)
        self.waitSince = None           # since when everybody is in the war rooms
        self.warLogAt = 0.0             # when the log last said so
        self.noPoseSince = None         # since when the director has had nothing to show in play (FOLLOW_AFTER)
        self.followSince = 0.0          # when the camera was last given to the game's follow view
        self.followPlay = False         # ... in the middle of play, for want of anything to show (FOLLOW_MIN)
        self.followNum = -1             # player number the game's follow view was last given
        self.followAt = 0.0             # ... and when
        self.followAstray = 0           # numbers in a row that turned out to be with nobody (FOLLOW_ASTRAY)
        self.uiAskAt = 0.0              # when the overlay was last asked back
        self.uiHidden = False           # the game's overlay is switched off (celebration room)
        self.matchPlayers = 0           # players in the match this game is showing (ObsStreamer picks the fullest)

    @property
    def tag(self):
        return f"[{self.index + 1}:{self.exe}:{self.port}]"

    def log(self, msg):
        log(f"{self.tag} {msg}")

    def set_status(self, status):
        if status != self.status:
            self.status, self.statusSince = status, time.time()

    def get_session(self):
        """Returns (state, response): "match" (200), "no_match" (404 / lobby) or "down"."""
        if self.pipe:
            self.drop_pipe()  # one request at a time from here on: an answer still in flight would be out of date
        if self.http is None or self.http.port != self.port:  # first call, or this slot moved to another port
            if self.http is not None:
                self.http.close()
            self.http = http.client.HTTPConnection("127.0.0.1", self.port, timeout=API_TIMEOUT)
        for mayRetry in (True, False):
            reused = self.http.sock is not None
            try:
                asked = time.time()
                self.http.request("GET", "/session")
                reply = self.http.getresponse()
                r = SessionResponse(reply.status, reply.read())
                took = time.time() - asked
                self.apiLatency = took if not self.apiLatency else 0.8 * self.apiLatency + 0.2 * took
                break
            except (OSError, http.client.HTTPException) as e:
                self.http.close()
                # A kept-alive connection can have been dropped while idle: try once on a new one. Timeouts aren't
                # retried, so a hung game still costs API_TIMEOUT and no more.
                if not (mayRetry and reused and isinstance(e, ConnectionError)):
                    return "down", None
        if r.status_code == 200:
            return "match", r
        return "no_match", r

    def drop_pipe(self):
        """Switch read-ahead off and close its connections (an answer still in flight is thrown away)."""
        for conn in self.pipe:
            conn.close()
        self.pipe, self.pipePending, self.pipeQuick, self.apiLatency = [], None, 0, 0.0

    def get_session_paced(self):
        """get_session() for the capture loop, which calls it once per frame (every 1/FRAMERATE s).

        The game answers /session one to two of its own frames after the request arrives. Fast game: the answer is
        back well within a frame time and this is plain get_session(). Slow game (measured 2026-11-10: the desktop was
        a remote session refreshing at 32 Hz, the game ran at 32 fps, every answer took 62 ms): one request at a time
        gave 16 frames/s. Two connections asked one frame time apart are answered on different game frames - the same
        live game gave 32 different frames/s that way (asked at the same moment they return the same frame twice).
        So while answers are slower than a frame time, each call asks on the free connection and returns the answer
        to the request the call before it sent. Frames stay in order; nothing is asked twice."""
        if self.pipe and self.pipePort != self.port:
            self.drop_pipe()
        if not self.pipe and self.apiLatency <= PIPE_ENTER:
            return self.get_session()
        try:
            if not self.pipe:
                self.pipe = [http.client.HTTPConnection("127.0.0.1", self.port, timeout=API_TIMEOUT) for _ in range(2)]
                self.pipePort, self.pipeQuick = self.port, 0
                if not self.pipeLogged:
                    self.pipeLogged = True
                    self.log(f"API answers take {self.apiLatency * 1000:.0f} ms (the game is running at a low frame "
                             f"rate) - reading ahead on a second connection to keep up to {FRAMERATE} frames/s")
                self.pipeGap, self.pipeLast = PIPE_ENTER, None
                self.pipeSent = time.time()
                self.pipe[0].request("GET", "/session")
                self.pipePending = 0
            leaving = self.pipeQuick >= PIPE_LEAVE_AFTER
            for again in (True, False):
                ahead = 1 - self.pipePending
                if not leaving:
                    # Two requests that arrive in the same game frame get the same answer: keep them pipeGap apart.
                    wait = self.pipeSent + self.pipeGap - time.time()
                    if wait > 0:
                        time.sleep(wait)
                    self.pipeSent = time.time()
                    self.pipe[ahead].request("GET", "/session")
                waited = time.time()
                reply = self.pipe[self.pipePending].getresponse()
                r = SessionResponse(reply.status, reply.read())
                waited = time.time() - waited
                if leaving:
                    break
                self.pipePending = ahead
                self.pipeQuick = self.pipeQuick + 1 if waited < PIPE_QUICK else 0
                if r.content != self.pipeLast:
                    self.pipeGap = max(PIPE_ENTER, self.pipeGap * 0.97)  # creep back towards one frame time
                    break
                # The same frame again: the two requests were less than a game frame apart. Space them out more and
                # (once per call, so a paused or frozen game still shows as unchanged) fetch the next frame instead.
                self.pipeGap = min(PIPE_GAP_MAX, self.pipeGap * 1.3)
                if not again:
                    break
            self.pipeLast = r.content
        except (OSError, http.client.HTTPException) as e:
            self.drop_pipe()
            if isinstance(e, TimeoutError):
                return "down", None  # a hung game: API_TIMEOUT has already been spent, don't spend it twice
            return self.get_session()
        if leaving:
            self.drop_pipe()  # nothing is in flight: back to one request at a time
        if r.status_code == 200:
            return "match", r
        return "no_match", r

    def processes(self):
        """This slot's game processes, found by its exe name - still right if the game re-spawns itself."""
        procs = find_processes(self.exe)
        for proc in procs:
            try:
                self.games.setdefault(proc.pid, proc.create_time())
            except psutil.Error:
                pass
        return procs

    def crash_reporters(self):
        """Crash reporters started by this slot's games - never ones belonging to your own game."""
        found = []
        for reporter in find_processes(CRASH_REPORTER_EXE):
            try:
                started = self.games.get(reporter.ppid())
                if started is not None and reporter.create_time() >= started:
                    found.append(reporter)
            except psutil.Error:
                pass
        return found

    def crash_reason(self):
        if not self.processes():
            return "Echo VR is not running"
        if self.crash_reporters():
            return "crash reporter is open"
        return None

    def kill(self):
        procs = self.processes()
        procs += self.crash_reporters()
        if procs:
            self.log(f"Closing {len(procs)} process(es)")
            kill_processes(procs, self.tag)
        if self.popen is not None:
            self.popen.poll()  # release the process handle
            self.popen = None
        self.games.clear()
        self.drop_pipe()
        self.pipeLogged = False
        if self.cam is not None:
            self.cam.stop()
        self.cam, self.camTaken, self.camOff, self.camSeen, self.camOffSince, self.camAskAt = None, False, False, False, None, 0.0
        self.director, self.roomSince, self.roomGone, self.roomLeftAt, self.waitSince = None, None, None, 0.0, None
        self.noPoseSince, self.followSince, self.followPlay = None, 0.0, False
        self.followNum, self.followAt, self.uiAskAt, self.uiHidden, self.matchPlayers = -1, 0.0, 0.0, False, 0
        self.followAstray = 0

    def launch(self, sid):
        capArgs, capNote = fps_cap_args()
        cmd = [os.path.join(GAME_DIR, self.exe), *LAUNCH_ARGS, *capArgs, "-lobbyid", sid, "-httpport", str(self.port)]
        self.log(f"Frame rate: {capNote}")
        self.popen = None
        dlls = [os.path.join(PLUGIN_DIR, STATS_DLL_NAME)]
        if EVENT_LOG_ENABLED:
            dlls.append(os.path.join(PLUGIN_DIR, EVENT_DLL_NAME))
            os.environ["ECHO_EVENT_LOG"] = "1"  # inherited by the game: this is what switches its logging on
            os.environ["ECHO_EVENT_LOG_DIR"] = ecranked_paths.subdir("eventlogs")  # raw logs go to the data root
        if SKIP_INTRO:
            dlls.append(os.path.join(PLUGIN_DIR, SKIP_INTRO_DLL_NAME))
        dlls = [d for d in dlls if os.path.isfile(d)]
        if INJECT_PLUGINS and dlls:
            try:
                launched = time.time()
                self.popen = launch_with_plugins(cmd, GAME_DIR, dlls)
                if EVENT_LOG_ENABLED:
                    EVENT_PIDS.setdefault(sid, []).append(self.popen.pid)  # every game process of a match (a relaunch adds one)
                    EVENT_LAUNCH[self.popen.pid] = launched
                    self.log(f"Event log: process {self.popen.pid} -> match {sid}")
            except Exception:
                log_error(f"loading the plugins into {self.exe} - starting it without them")
        if self.popen is None:
            self.popen = subprocess.Popen(
                cmd,
                cwd=GAME_DIR,
                # The game prints its log to whatever stdout it is given (it also writes _local/r14logs),
                # so discard it instead of flooding this window. Own process group: Ctrl+C here doesn't
                # reach the games.
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        try:
            self.games[self.popen.pid] = psutil.Process(self.popen.pid).create_time()
        except psutil.Error:
            pass
        self.lastLaunch = time.time()

    def join(self, sid):
        """(Re)launch this slot's game to spectate `sid`, one game at a time (see _joinLock).
        Returns (first 200 response, session it actually landed in, None) or (None, None, why it failed)."""
        self.set_status("waiting to join")
        turn = JoinTurn()
        if not turn.take():
            return None, None, "stopped"
        try:
            result = self._join(sid, turn)
            if result[0] is not None:
                turn.pass_on(JOIN_GAP)  # got in (if the turn wasn't already passed on when it asked for its lobby)
            return result
        finally:
            turn.pass_on()  # failed / stopped: the next game may start straight away

    def game_logs(self):
        """This launch's own game log(s). Echo VR names each log after its process id:
        _local/r14logs/[r14(client)]-[date]_[time]_<pid>.log"""
        logs = os.path.join(GAME_DIR, os.pardir, os.pardir, "_local", "r14logs")
        suffixes = tuple(f"_{pid}.log" for pid in self.games)
        if not suffixes:
            return []
        try:
            paths = [os.path.join(logs, n) for n in os.listdir(logs) if n.endswith(suffixes)]
            # skip old logs of processes that happened to have the same id
            return [p for p in paths if os.path.getmtime(p) >= self.lastLaunch - 5]
        except OSError:
            return []

    def asked_for_lobby(self):
        """True once this slot's game has logged 'requesting join lobby'."""
        for path in self.game_logs():
            try:
                with open(path, "rb") as f:
                    if b"requesting join lobby" in f.read():
                        return True
            except OSError:
                pass
        return False

    def saw_disconnect(self):
        """True once this launch's game has logged losing its matchmaker connection (its API won't come back)."""
        for path in self.game_logs():
            try:
                with open(path, "rb") as f:
                    if DISCONNECT_LOG_LINE in f.read():
                        return True
            except OSError:
                pass
        return False

    def screen_error(self):
        """Text of an error shown in this game's window ("Server shutdown" ...), else None. Reads the window at most
        every SCREEN_CHECK_EVERY seconds; call it only while the game is not in a match."""
        if not SCREEN_ERRORS_ENABLED or os.name != "nt" or time.time() - self.lastScreenCheck < SCREEN_CHECK_EVERY:
            return None
        self.lastScreenCheck = time.time()
        procs = self.processes()
        hwnd = _game_hwnd({p.pid for p in procs}) if procs else None
        try:
            info = screen_text(hwnd) if hwnd else None
        except Exception:
            info = None
        if not info:
            if hwnd and time.time() - self.lastReadFailLog >= 60:  # never fail silently: say so (at most once a minute)
                self.lastReadFailLog = time.time()
                self.log("Screen error detection: could not read the game window (no usable data from screen_text.ps1)")
            return None
        if not info.get("black"):
            self.blackReads = 0
        else:
            # a black capture is normal while the game is still loading: only warn if it stays black
            self.blackReads += 1
            if self.blackReads >= 6 and not self.blackWarned:
                self.blackWarned = True
                self.log("Screen error detection: this game's window has read as black for 30s+, "
                         "so on-screen errors can't be seen")
        for part in (info.get("text") or "").split(" | "):
            if SCREEN_ERROR_RE.search(part):
                return part.strip()
        return None

    def hung_at_startup(self):
        """The game created its log but never wrote to it (seen when the GPU had no memory left)."""
        paths = self.game_logs()
        try:
            return bool(paths) and all(os.path.getsize(p) == 0 for p in paths)
        except OSError:
            return False

    def _join(self, sid, turn):
        self.kill()
        if matchList.is_over(sid):
            # it may have ended while this slot waited for its turn
            self.log(f"{sid} ended before we got in")
            return None, None, "match ended"
        self.set_status("starting game")
        if self.processes():
            # Never put a second game into a match while the old one may still be in it
            self.log("ERROR: the previous game would not close - not launching another one")
            return None, None, "old game still running"
        if not ensure_exe(self.exe):
            return None, None, "no exe"
        if self.port is None or port_in_use(self.port):
            old = self.port
            self.port = claim_port(old)
            if old is not None:
                self.log(f"Port {old} was taken by another program, switched to {self.port}")
        self.log(f"Launching to spectate {sid}")
        try:
            self.launch(sid)
        except OSError as e:
            self.log(f"Could not launch: {e}")
            return None, None, "launch failed"
        self.set_status("joining")
        start = time.time()
        while time.time() - start < JOIN_TIMEOUT and not stopEvent.is_set():
            if turn.held and self.asked_for_lobby():
                turn.pass_on(JOIN_GAP)  # logged in and asked for its lobby: the next game can follow soon
            if time.time() - start >= STARTUP_HANG and self.hung_at_startup():
                self.log(f"Hung at start-up: its log is still empty after {STARTUP_HANG}s "
                         f"(the GPU may be out of memory for another game)")
                return None, None, "hung at startup"
            state, r = self.get_session()
            if state == "match":
                landed = session_id_of(r.content)
                if landed:
                    return r, landed, None
            elif state == "down":
                reason = self.crash_reason()
                if reason:
                    self.log(f"Echo VR died while joining ({reason})")
                    return None, None, "died"
            if matchList.is_over(sid):
                self.log(f"{sid} ended before we got in")
                return None, None, "match ended"
            hit = self.screen_error()
            if hit:
                self.log(f'Screen shows "{hit}" - force closing the game')
                return None, None, "screen error"
            time.sleep(1)
        if stopEvent.is_set():
            return None, None, "stopped"
        self.log(f"Did not get into a match within {JOIN_TIMEOUT}s")
        return None, None, "timeout"


# =============================================================================
# Saving
# =============================================================================

def replay_root():
    drive = os.path.splitdrive(REPLAY_ROOT)[0]
    if not drive or os.path.exists(drive + os.sep):
        return REPLAY_ROOT
    return FALLBACK_REPLAY_ROOT


LIBDEFLATE_MAX_BYTES = 1_500_000_000   # bigger captures use plain zlib (libdeflate holds the whole file in memory)


def verify_zip(path, name, rawPath):
    """Read a finished zip back: a bad zip must never replace the raw capture. Raises ValueError / BadZipFile."""
    with zipfile.ZipFile(path) as zc:
        if zc.testzip() is not None or zc.getinfo(name).file_size != os.path.getsize(rawPath):
            raise ValueError(f"{os.path.basename(path)} failed its read-back check")


def write_zip_libdeflate(path, name, rawPath):
    """Write a one-entry zip whose data is a standard deflate stream packed by libdeflate level 12 (~13% smaller
    than zlib 6, readable by every zip tool). The finished zip is read back and CRC-checked before this returns True.
    Returns False (nothing usable written) when libdeflate isn't installed or the capture is too large."""
    if _libdeflate is None or os.path.getsize(rawPath) >= LIBDEFLATE_MAX_BYTES:
        return False
    with open(rawPath, "rb") as f:
        data = f.read()
    packed = bytes(_libdeflate.deflate_compress(data, 12))
    crc = zlib.crc32(data) & 0xFFFFFFFF
    now = time.localtime()
    dosTime = (now.tm_hour << 11) | (now.tm_min << 5) | (now.tm_sec // 2)
    dosDate = ((now.tm_year - 1980) << 9) | (now.tm_mon << 5) | now.tm_mday
    nm = name.encode("utf-8")
    local = struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0, 8, dosTime, dosDate, crc, len(packed), len(data), len(nm), 0)
    central = struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, 0, 8, dosTime, dosDate, crc, len(packed), len(data),
                          len(nm), 0, 0, 0, 0, 0, 0)
    with open(path, "wb") as out:
        out.write(local + nm + packed)
        offset = out.tell()
        out.write(central + nm)
        size = out.tell() - offset
        out.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, 1, 1, size, offset, 0))
    with zipfile.ZipFile(path) as zc:  # read it back: a bad zip must never replace the raw capture
        info = zc.infolist()[0]
        if info.compress_type != zipfile.ZIP_DEFLATED or zc.testzip() is not None or info.file_size != len(data):
            raise ValueError("libdeflate zip failed its read-back check")
    return True


# --- plugin DLLs (stats + event log) --------------------------------------------------------------------------
# EchoCombatSessionStats.dll (combat_api) adds per-player combat stats and last_kill to /session. EchoEventLog.dll logs
# the game's network messages (only in games started with ECHO_EVENT_LOG=1). They are loaded into each spectator game
# right after it is created (suspended), by queueing LoadLibraryW calls on its main thread - the game's files are not
# touched. The single-file bundle (build_bundle.py) fills BUNDLED_FILES = {"EchoCombatSessionStats.dll": bytes, ...}
# and unpacks them to PLUGIN_DIR; when running from source, put the DLLs in that folder yourself.
BUNDLED_FILES = {}
PLUGIN_DIR = os.path.join(SCRIPT_DIR, "plugins")
STATS_DLL_NAME = "EchoCombatSessionStats.dll"
EVENT_DLL_NAME = "EchoEventLog.dll"
# SkipIntro.dll runs the start-up logo script 40x faster. A spectator game otherwise sits in the main menu for 10 s after
# logging in before it begins multiplayer (measured 2026-11-10: lobby request 17.6 s after launch without it, 7.8-8.2 s
# with it). Loaded the same way as the other two; NOT through NEVR's plugin list, where it crashes the game at start.
# Set ECHO_SKIP_INTRO=0 before starting to switch it off.
SKIP_INTRO_DLL_NAME = "SkipIntro.dll"
SKIP_INTRO = os.environ.get("ECHO_SKIP_INTRO", "1") == "1"
INJECT_PLUGINS = True  # set False to launch the games plainly
SUPPORTED_ECHOVR = (0x6452DFF6, 0x2231000)  # PE timestamp and SizeOfImage of the echovr.exe the DLLs were made for


def echovr_build_supported():
    """(True/False/None, text): is GAME_DIR's echovr.exe the build the plugins support? None if it can't be read."""
    path = os.path.join(GAME_DIR, SOURCE_EXE)
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
        pe = struct.unpack_from("<I", head, 0x3C)[0]
        stamp = struct.unpack_from("<I", head, pe + 8)[0]
        size = struct.unpack_from("<I", head, pe + 24 + 56)[0]
    except (OSError, struct.error):
        return None, f"could not read {path}"
    if (stamp, size) == SUPPORTED_ECHOVR:
        return True, "the supported Echo VR build"
    return False, (f"{SOURCE_EXE} is a different Echo VR build (timestamp 0x{stamp:08x}, size 0x{size:x}) than the "
                   "stats plugin was made for - the extra stats will be missing")


def ensure_stats_plugins():
    """Unpack the bundled plugin DLLs into PLUGIN_DIR (only what is missing or changed). Returns messages."""
    notes = []
    for name, data in BUNDLED_FILES.items():
        if not name.lower().endswith(".dll"):
            continue
        target = os.path.join(PLUGIN_DIR, name)
        try:
            os.makedirs(PLUGIN_DIR, exist_ok=True)
            same = False
            if os.path.isfile(target):
                with open(target, "rb") as f:
                    same = f.read() == data
            if not same:
                with open(target, "wb") as f:
                    f.write(data)
                notes.append(f"unpacked {name}")
        except OSError as e:
            notes.append(f"could not write {target} ({e}) - it is in use; stop recording and try again")
    if not os.path.isfile(os.path.join(PLUGIN_DIR, STATS_DLL_NAME)):
        notes.append(f"{STATS_DLL_NAME} is not in {PLUGIN_DIR} - the extra combat stats will be missing")
    return notes


class _Spawned:
    """Stands in for subprocess.Popen for a game started by launch_with_plugins (only .pid and .poll() are used)."""

    def __init__(self, pid):
        self.pid = pid

    def poll(self):
        return None


def launch_with_plugins(cmd, cwd, dlls):
    """Start cmd suspended, queue LoadLibraryW(dll) for each dll on its main thread, resume. Returns a _Spawned."""
    from ctypes import wintypes

    class STARTUPINFO(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD)] + [(f"f{i}", ctypes.c_void_p) for i in range(17)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE), ("pid", wintypes.DWORD),
                    ("tid", wintypes.DWORD)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.VirtualAllocEx.restype = ctypes.c_void_p
    k32.VirtualAllocEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    k32.WriteProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                       ctypes.POINTER(ctypes.c_size_t)]
    k32.GetProcAddress.restype = ctypes.c_void_p
    k32.GetProcAddress.argtypes = [wintypes.HMODULE, ctypes.c_char_p]
    k32.GetModuleHandleW.restype = wintypes.HMODULE
    k32.QueueUserAPC.argtypes = [ctypes.c_void_p, wintypes.HANDLE, ctypes.c_size_t]
    k32.ResumeThread.argtypes = [wintypes.HANDLE]
    si, pi = STARTUPINFO(), PROCESS_INFORMATION()
    si.cb = ctypes.sizeof(si)
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd))
    # CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW (no console: the game's log output goes nowhere)
    if not k32.CreateProcessW(cmd[0], line, None, None, False, 0x4 | 0x200 | 0x08000000, None, cwd,
                              ctypes.byref(si), ctypes.byref(pi)):
        raise OSError(f"CreateProcess failed ({ctypes.get_last_error()})")
    try:
        loadLibrary = k32.GetProcAddress(k32.GetModuleHandleW("kernel32.dll"), b"LoadLibraryW")
        for dll in dlls:  # the APCs run in the order they were queued
            path = (dll + "\0").encode("utf-16-le")
            remote = k32.VirtualAllocEx(pi.hProcess, None, len(path), 0x3000, 0x04)  # COMMIT|RESERVE, READWRITE
            written = ctypes.c_size_t()
            if not remote or not k32.WriteProcessMemory(pi.hProcess, remote, path, len(path), ctypes.byref(written)):
                raise OSError(f"could not write into the game ({ctypes.get_last_error()})")
            if not k32.QueueUserAPC(loadLibrary, pi.hThread, remote):
                raise OSError(f"QueueUserAPC failed ({ctypes.get_last_error()})")
        k32.ResumeThread(pi.hThread)
    except Exception:
        k32.TerminateProcess(pi.hProcess, 1)
        raise
    finally:
        k32.CloseHandle(pi.hThread)
        k32.CloseHandle(pi.hProcess)
    return _Spawned(pi.pid)


# Event log: every network message of the spectator games is logged to <data root>\eventlogs (roughly 2 MB per minute
# per game) and decoded into events\ after each match. On by default: as an opt-in it silently stopped whenever the
# program was started without the variable. Set ECHO_EVENT_LOG=0 before starting to switch it off.
EVENT_LOG_ENABLED = os.environ.get("ECHO_EVENT_LOG", "1") == "1"
EVENT_PIDS = {}  # match id -> [pids of the games that logged it]
EVENT_LAUNCH = {}  # pid -> when the game was launched (Unix seconds)


def decode_match_events(sessionId, replayPath):
    """After a match: turn its raw event log into events/<SessionID>.json (see decode_events.py)."""
    if not EVENT_LOG_ENABLED:
        return
    import decode_events
    pids = EVENT_PIDS.get(sessionId) or []
    # an earlier recorder run may have logged part of this match: APICapture.log remembers its processes
    earlier = {k.upper(): v for k, v in decode_events.logged_runs().items()}.get(sessionId.upper(), {})
    if not pids and not earlier:
        log(f"{sessionId}: events not saved, this run of the recorder did not log this match")
        return
    launches = dict(earlier)
    for pid in pids:
        path = decode_events.event_file(pid)
        if path:
            launches[path] = EVENT_LAUNCH.get(pid) or launches.get(path)
    if not launches:
        log(f"{sessionId}: events not saved, raw event log not found for process(es) {pids}")
        return
    decode_events.decode(list(launches), ecranked_paths.replay_parts(sessionId, replayPath),
                         os.path.join(decode_events.OUT_DIR, sessionId + ".json"), sessionId, launch_times=launches, log=log)


EVENT_LOG_NAME_RE = re.compile(r"^events-(\d+)\.jsonl$")
_compressLock = threading.Lock()


def compress_event_log(path):
    """Gzip one finished raw event log to <path>.gz and remove the original, only once the copy has read back identical.
    A .gz already there is kept and added to (process ids get re-used; gzip readers read the parts in sequence). Its
    last part's checksum shows if this exact log is already in it (a run that stopped before removing the original)."""
    target = path + ".gz"
    tmp = target + ".tmp"
    before = (os.path.getsize(path), os.path.getmtime(path))
    crc = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            crc = zlib.crc32(chunk, crc)
    oldSize = os.path.getsize(target) if os.path.isfile(target) else 0
    if oldSize:
        with open(target, "rb") as f:
            f.seek(-8, os.SEEK_END)
            if f.read(8) == struct.pack("<II", crc, before[0] & 0xFFFFFFFF):
                os.remove(path)
                return
        shutil.copyfile(target, tmp)
    with open(tmp, "ab" if oldSize else "wb") as raw, open(path, "rb") as f:
        with gzip.GzipFile(filename=os.path.basename(path), mode="wb", fileobj=raw) as out:
            shutil.copyfileobj(f, out, 1 << 20)
    check = size = 0
    with open(tmp, "rb") as raw:
        raw.seek(oldSize)
        with gzip.GzipFile(fileobj=raw) as z:
            for chunk in iter(lambda: z.read(1 << 20), b""):
                check = zlib.crc32(chunk, check)
                size += len(chunk)
    if (check, size) != (crc, before[0]) or (os.path.getsize(path), os.path.getmtime(path)) != before:
        os.remove(tmp)
        raise OSError("changed while compressing, or the copy did not read back identical")
    os.replace(tmp, target)
    os.remove(path)


def game_process_running(pid):
    """True if pid is a running game. Windows re-uses process ids, so another program having this id means nothing.
    If the process can't be identified, assume it is a game."""
    try:
        return psutil.Process(pid).name().lower().startswith("echovr")
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:
        return True


def compress_idle_event_logs():
    """Compress every raw event log nothing can still be writing: never touch a file a running game may still have open
    (see "Lessons" in the README), so its game must be gone and the file idle for ecranked_paths.IDLE_SECONDS."""
    if not _compressLock.acquire(blocking=False):
        return  # another saving thread is on it
    try:
        folder = ecranked_paths.subdir("eventlogs")
        count = before = after = 0
        for name in sorted(os.listdir(folder)):
            m = EVENT_LOG_NAME_RE.match(name)
            if not m:
                continue
            path = os.path.join(folder, name)
            try:
                size = os.path.getsize(path)
                if time.time() - os.path.getmtime(path) < ecranked_paths.IDLE_SECONDS or game_process_running(int(m[1])):
                    continue
                oldGz = os.path.getsize(path + ".gz") if os.path.isfile(path + ".gz") else 0
                compress_event_log(path)
                count += 1
                before += size
                after += os.path.getsize(path + ".gz") - oldGz
            except OSError as e:
                log(f"Could not compress event log {name} (kept as it is): {e}")
        if count:
            log(f"Compressed {count} event log(s): {before / 1e6:.1f} MB -> {after / 1e6:.1f} MB")
    finally:
        _compressLock.release()


# Per-match combat stats go here, completely separate from the replay folder (change the path if you like)
sys.path.insert(0, SCRIPT_DIR)
import ecranked_paths  # noqa: E402  (data folders: default E:\ECRanked, see ecranked_paths.py)
COMBAT_STATS_DIR = ecranked_paths.subdir("combat_stats")
STATS_SAMPLE_EVERY = 60  # frames between stat samples (~2 s)
# combat_api (EchoCombatSessionStats.dll) adds these to teams[N].players[M].stats in /session
COMBAT_STAT_KEYS = (("kills", "CombatKills", int), ("assists", "CombatAssists", int), ("deaths", "CombatDeaths", int),
                    ("damage", "CombatDamage", float), ("damage_taken", "CombatDamageTaken", float),
                    ("damage_taken_raw", "CombatDamageTakenRaw", float), ("eliminations", "CombatEliminations", int),
                    ("objective_eliminations", "CombatObjectiveEliminations", int),
                    ("objective_time", "CombatObjectiveTime", float), ("objective_damage", "CombatObjectiveDamage", float),
                    ("hill_captures", "CombatHillCaptures", int), ("hill_defends", "CombatHillDefends", int),
                    # current_elimination_streak and elimination_death_ratio can go down, so the highest value seen
                    # says nothing about the match: they stay in the replay frames only.
                    ("best_elimination_streak", "CombatBestEliminationStreak", int), ("healing", "CombatHealing", float),
                    ("healing_received", "CombatHealingReceived", float), ("teammate_healing", "CombatTeammateHealing", float),
                    ("stuns", "CombatStuns", int), ("stuns_received", "CombatStunsReceived", int),
                    ("scans", "CombatScans", int), ("scans_received", "CombatScansReceived", int),
                    ("suicides", "CombatSuicides", int), ("self_damage", "CombatSelfDamage", float),
                    ("solo_kills", "CombatSoloKills", int), ("headshot_kills", "CombatHeadshotKills", int))


def collect_combat_stats(rawPath):
    """{player name: {stat key: value}} from a raw capture, or {} when the game wasn't running combat_api.
    The counters only go up, so the highest value seen wins. Frames are sampled, not all parsed, to stay cheap."""
    with open(rawPath, "rb") as f:
        data = f.read()
    # Every STATS_SAMPLE_EVERY-th frame plus the last frame of each attempt (attempts are separated by blank
    # lines): players who left before the end are still seen, and a relaunch resetting the stats loses nothing.
    lasts, previous, n = [], None, 0
    for line in data.split(NEWLINE):
        if line:
            previous = line
            n += 1
            if n % STATS_SAMPLE_EVERY == 0:
                lasts.append(line)
        elif previous is not None:
            lasts.append(previous)
            previous = None
    if previous is not None:
        lasts.append(previous)
    players = {}
    for line in lasts:
        try:
            frame = json.loads(line.partition(b"\t")[2])
        except ValueError:
            continue
        for team in (frame.get("teams") or [])[:2]:  # blue, orange - the third team is spectators
            for p in team.get("players") or []:
                stats, name = p.get("stats"), p.get("name")
                if not name or not isinstance(stats, dict) or "kills" not in stats:
                    continue
                best = players.setdefault(name, {})
                best["userid"] = None if p.get("userid") is None else str(p["userid"])  # stable account id (as text: it exceeds what JavaScript can hold)
                for key, _, kind in COMBAT_STAT_KEYS:
                    value = stats.get(key)
                    if isinstance(value, (int, float)):
                        best[key] = max(best.get(key, 0), kind(value))
    return players


def save_match_stats(SessionID, rawPath):
    """Write one <name>.json per player to <replay folder>/stats/<SessionID>/, in the same shape as the stats
    uploads ({"displayname", "stats": {"combat": {"CombatKills": {"op": "add", "val": n}, ...}}})."""
    players = collect_combat_stats(rawPath)
    if not players:
        return
    outDir = os.path.join(COMBAT_STATS_DIR, SessionID)
    os.makedirs(outDir, exist_ok=True)
    for name, best in players.items():
        combat = {out: {"op": "add", "val": kind(best.get(key, 0))} for key, out, kind in COMBAT_STAT_KEYS}
        safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:100] or "player"
        with open(os.path.join(outDir, f"{safe}.json"), "w", encoding="utf-8") as f:
            # mode / lobby_type: MatchList.refresh only ever lets public echo_combat matches through to be recorded
            json.dump({"format": "ecranked.player_stats", "schema_version": 1, "displayname": name, "userid": best.get("userid"), "sessionid": SessionID,
                       "mode": "echo_combat", "lobby_type": "public",
                       "stats": {"combat": dict(sorted(combat.items()))}}, f)
    log(f"Saved combat stats for {len(players)} player(s) to {outDir}")


# --- Combining split captures -------------------------------------------------------------------------------------
# A recorder restart (or a relaunch into a match that was already saved once) used to leave several replay files of one
# match - and a later part could even replace an earlier one of the same name. Now every save first gathers the replay
# files this match already has, combines their frames with the new capture (in time order, duplicates dropped, a blank
# line where the capture really has a gap) and writes ONE file. The superseded files are moved to <replay root>\_merged_parts
# (never deleted) once the combined file has been read back and verified.
MERGE_GAP_S = 2.0            # frames further apart than this are separated by a blank line (a gap in the capture)
MERGED_PARTS_DIR = "_merged_parts"


def replay_files_of(SessionID, root=None):
    """Every saved replay file of this match in the replay folder (any map folder), sorted by name."""
    root = root or replay_root()
    found = {}
    try:
        folders = [os.path.join(root, d) for d in os.listdir(root)]
    except OSError:
        return []
    needle = SessionID.lower()
    for folder in folders:
        if not os.path.isdir(folder) or os.path.basename(folder) == MERGED_PARTS_DIR:
            continue
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            low = name.lower()
            if needle in low and low.endswith(".echoreplay"):
                path = os.path.join(folder, name)
                found[os.path.normcase(path)] = path
    return sorted(found.values())


def index_replays(root=None):
    """{session id (upper): [replay files]} for every replay in the replay folder - one directory walk, not one per match."""
    root = root or replay_root()
    index = {}
    try:
        folders = [os.path.join(root, d) for d in os.listdir(root)]
    except OSError:
        return index
    for folder in folders:
        if not os.path.isdir(folder) or os.path.basename(folder) == MERGED_PARTS_DIR:
            continue
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            m = SESSION_IN_NAME_RE.search(name)
            if m and name.lower().endswith(".echoreplay"):
                index.setdefault(m.group(0).upper(), []).append(os.path.join(folder, name))
    return index


SESSION_IN_NAME_RE = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")


def read_replay_frames(path, frames):
    """Add every frame of a saved replay (zip) or raw capture to frames = {timestamp bytes: body bytes}.
    A timestamp already there keeps its first body (two copies of one capture only count once)."""
    def take(fh):
        for line in fh:
            stamp, _, body = line.rstrip(b"\r\n").partition(b"\t")
            body = body.strip()
            if body and stamp.strip():
                frames.setdefault(stamp.strip(), body)
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if names:
                with z.open(names[0]) as fh:
                    take(fh)
    else:
        with open(path, "rb") as fh:
            take(fh)


def _stamp_seconds(stamp):
    try:
        return datetime.fromisoformat(stamp.decode("ascii", "replace")).timestamp()
    except ValueError:
        return None


def write_merged_raw(frames, outPath):
    """Write {timestamp: body} as one raw capture in time order, a blank line marking each gap. Returns (frames, first stamp)."""
    stamps = sorted(frames)
    prev = None
    with open(outPath, "wb") as f:
        for stamp in stamps:
            t = _stamp_seconds(stamp)
            if prev is not None and t is not None and t - prev > MERGE_GAP_S:
                f.write(NEWLINE)
            f.write(stamp + b"\t" + frames[stamp] + NEWLINE)
            prev = t if t is not None else prev
    return len(stamps), (stamps[0].decode("ascii", "replace") if stamps else None)


def combine_with_saved(SessionID, rawPath, workDir):
    """If this match already has replay files, combine them with the raw capture into workDir/<SessionID>.merged.echoreplay.
    Returns (path to zip, start time text for the name, [superseded replay files], frames) - or (rawPath, None, [], frames)
    when there was nothing to combine."""
    parts = replay_files_of(SessionID)
    newFrames = count_frames(rawPath)
    if not parts:
        return rawPath, None, [], newFrames
    frames = {}
    for part in parts:
        try:
            read_replay_frames(part, frames)
        except (OSError, zipfile.BadZipFile, EOFError) as e:
            log(f"WARNING: {SessionID}: could not read the earlier replay {os.path.basename(part)} ({e}) - it is left alone")
            parts.remove(part)
    earlier = len(frames)
    read_replay_frames(rawPath, frames)
    merged = os.path.join(workDir, f"{SessionID}.merged.echoreplay")
    total, first = write_merged_raw(frames, merged)
    log(f"{SessionID}: combining {len(parts)} earlier replay file(s) of this match ({earlier} frames) with this capture "
        f"({newFrames} frames) into one file of {total} frames")
    startTimeStr = None
    if first:
        try:
            startTimeStr = datetime.fromisoformat(first).strftime(TIME_FMT)
        except ValueError:
            pass
    return merged, startTimeStr, parts, total


def retire_replay_parts(parts, keep):
    """Move replay files that are now contained in `keep` to <replay root>\\_merged_parts\\<map folder>\\ (never deleted)."""
    for part in parts:
        if os.path.normcase(part) == os.path.normcase(keep):
            continue
        folder = os.path.join(replay_root(), MERGED_PARTS_DIR, os.path.basename(os.path.dirname(part)))
        target = os.path.join(folder, os.path.basename(part))
        n = 2
        while os.path.exists(target):
            target = os.path.join(folder, f"{os.path.splitext(os.path.basename(part))[0]} ({n}).echoreplay")
            n += 1
        try:
            os.makedirs(folder, exist_ok=True)
            os.replace(part, target)
        except OSError as e:
            log(f"WARNING: could not move the superseded replay {os.path.basename(part)} to {MERGED_PARTS_DIR} ({e}) - left in place")


def write_replay_zip(sourcePath, SessionID, echoReplayPath):
    """Zip one raw capture file to echoReplayPath (written as .part, read back and checked, then put in place)."""
    tmpPath = echoReplayPath + ".part"
    written = False
    if REPLAY_COMPRESSION == "libdeflate":
        try:
            written = write_zip_libdeflate(tmpPath, f"{SessionID}.echoreplay", sourcePath)
        except Exception:
            log_error(f"libdeflate zip of {SessionID} failed - using plain deflate instead")
        if not written and os.path.exists(tmpPath):
            os.remove(tmpPath)
    if not written:
        # zlib: "bzip2" / "lzma" when chosen, otherwise deflate level 6 (level 9 is only ~7% smaller for ~6x the CPU)
        method, level = {"bzip2": (zipfile.ZIP_BZIP2, 9), "lzma": (zipfile.ZIP_LZMA, None)}.get(
            REPLAY_COMPRESSION, (zipfile.ZIP_DEFLATED, 6))
        with zipfile.ZipFile(tmpPath, 'w', compression=method, compresslevel=level) as zipObj:
            zipObj.write(sourcePath, f"{SessionID}.echoreplay")
        verify_zip(tmpPath, f"{SessionID}.echoreplay", sourcePath)  # raises, keeping the raw capture, if it is bad
    return tmpPath


def save_replay(SessionID, mapName, StartTimeSTR, keepRaw=False):
    """Zip <WORK_DIR>/<SessionID>/<SessionID>.echoreplay into the replay folder, combined with any replay files this
    match already has (see "Combining split captures"). The raw capture is only deleted once the zip was written and
    checked, so a failure never loses a match. With keepRaw the raw capture stays as well (the match is still running:
    the next start resumes it, and that save combines everything into one file again)."""
    rawDir = os.path.join(WORK_DIR, SessionID)
    rawPath = os.path.join(rawDir, f"{SessionID}.echoreplay")
    if not os.path.isfile(rawPath) or os.path.getsize(rawPath) == 0:
        log(f"No frames captured for {SessionID}, nothing to save")
        shutil.rmtree(rawDir, ignore_errors=True)
        return
    replayFolder = os.path.join(replay_root(), MAP_FOLDERS.get(mapName, "other"))
    os.makedirs(replayFolder, exist_ok=True)
    sourcePath, combinedStart, parts, _frames = combine_with_saved(SessionID, rawPath, rawDir)
    echoReplayPath = os.path.join(replayFolder, f"[{combinedStart or StartTimeSTR}] {SessionID}.echoreplay")
    tmpPath = write_replay_zip(sourcePath, SessionID, echoReplayPath)
    os.replace(tmpPath, echoReplayPath)
    retire_replay_parts(parts, echoReplayPath)  # the combined file (now in place) has every frame of these, verified above
    log(f"Saved replay to {echoReplayPath}")
    with _statsLock:
        STATS["saved"] += 1
        STATS["last_saved"] = echoReplayPath
    try:
        save_match_stats(SessionID, sourcePath)  # a stats problem must never lose the replay
    except Exception:
        log_error(f"writing combat stats of {SessionID}")
    try:
        decode_match_events(SessionID, echoReplayPath)
    except Exception:
        log_error(f"decoding the game events of {SessionID}")
    try:
        import match_report  # matches/<SessionID>.json: every player's stats by userid (+ the decoded events if any)
        match_report.build(SessionID, echoReplayPath)
    except Exception:
        log_error(f"writing the match report of {SessionID}")
    try:
        import discoveries  # flags new stats / fields / weapons / tacmods / ordnance / maps / message types
        files = []
        if EVENT_PIDS.get(SessionID):
            import decode_events
            files = [decode_events.event_file(x) for x in EVENT_PIDS[SessionID]]
        discoveries.scan(SessionID, echoReplayPath, [f for f in files if f], log=log)
    except Exception:
        log_error(f"checking {SessionID} for new items")
    try:
        compress_idle_event_logs()  # this match's own log is compressed by a later save, once it has been idle long enough
    except Exception:
        log_error("compressing event logs")
    if keepRaw:
        log(f"{SessionID}: the match is still running, so its raw capture is kept - the next start resumes it")
        if sourcePath != rawPath:
            try:
                os.remove(sourcePath)
            except OSError:
                pass
    else:
        shutil.rmtree(rawDir, ignore_errors=True)


def combine_split_replays(sessions=None, log=log, rebuild_reports=True, force=False, busy=()):
    """Maintenance: matches that have more than one replay file (a restart split them) are combined into one file each.
    Only matches the recorder knows (a match report exists), whose files have been idle for a while and that are not
    being recorded right now. force=True (the "Combine replays..." button) also takes files touched recently and plain
    copies of one capture; `busy` = match ids being recorded now, which are never touched. Returns (combined, skipped)."""
    import match_report
    index = index_replays()
    if sessions is None:
        sessions = [os.path.basename(p)[:-5].upper() for p in glob.glob(os.path.join(match_report.OUT_DIR, "*.json"))]
    done = skipped = 0
    busy = {b.upper() for b in busy}
    for sid in sessions:
        sid = sid.upper()
        parts = index.get(sid) or []
        if len(parts) < 2:
            continue
        if sid in busy or os.path.isdir(os.path.join(WORK_DIR, sid)):
            log(f"{sid}: not combined, it is being recorded right now")
            skipped += 1
            continue
        try:
            if not force and any(time.time() - os.path.getmtime(p) < ecranked_paths.IDLE_SECONDS for p in parts):
                skipped += 1
                continue  # one of them may still be being written
            if not force and len(ecranked_paths.replay_parts(sid, parts[0])) < 2:
                continue  # copies of one capture, not parts of a split match: leave them
            workDir = os.path.join(WORK_DIR, "_combine", sid)
            os.makedirs(workDir, exist_ok=True)
            frames = {}
            for part in parts:
                read_replay_frames(part, frames)
            merged = os.path.join(workDir, f"{sid}.merged.echoreplay")
            total, first = write_merged_raw(frames, merged)
            startTimeStr = datetime.fromisoformat(first).strftime(TIME_FMT)
            mapName = None
            with open(merged, "rb") as f:
                m = re.search(rb'"map_name"\s*:\s*"([^"]+)"', f.readline())
                mapName = m.group(1).decode() if m else None
            folder = os.path.join(replay_root(), MAP_FOLDERS.get(mapName, os.path.basename(os.path.dirname(parts[0]))))
            os.makedirs(folder, exist_ok=True)
            target = os.path.join(folder, f"[{startTimeStr}] {sid}.echoreplay")
            tmp = write_replay_zip(merged, sid, target)
            os.replace(tmp, target)
            retire_replay_parts(parts, target)
            shutil.rmtree(os.path.dirname(workDir), ignore_errors=True)
            log(f"Combined {len(parts)} replay files of {sid} into {target} ({total} frames)")
            done += 1
            if rebuild_reports:
                try:
                    match_report.build(sid, target)
                except Exception:
                    log_error(f"rebuilding the match report of {sid} after combining its replays")
        except Exception:
            log_error(f"combining the replay files of {sid}")
    return done, skipped


def save_replay_safe(SessionID, mapName, StartTimeSTR, keepRaw=False):
    try:
        save_replay(SessionID, mapName, StartTimeSTR, keepRaw)
    except Exception:
        with _statsLock:
            STATS["save_failed"] += 1
        log_error(f"saving {SessionID} (raw capture kept, will retry on next start)")


_saveThreads = []
_saveLock = threading.Lock()


def start_save(SessionID, mapName, StartTimeSTR, keepRaw=False):
    """Save a finished capture on its own thread (zipping takes ~20 s). The thread is remembered so that shutdown()
    and setup() can wait for it: a new run must never scan for leftovers while a save is still removing one."""
    th = threading.Thread(target=save_replay_safe, daemon=False, name=f"save-{SessionID[:8]}",
                          args=(SessionID, mapName, StartTimeSTR, keepRaw))
    with _saveLock:
        _saveThreads[:] = [t for t in _saveThreads if t.is_alive()] + [th]
    th.start()
    return th


def saves_running():
    """How many captures are being saved right now."""
    with _saveLock:
        _saveThreads[:] = [t for t in _saveThreads if t.is_alive()]
        return len(_saveThreads)


def wait_for_saves(timeout=900):
    """Block until every save thread has finished. Returns False if some were still running after `timeout` seconds."""
    end = time.time() + timeout
    said = 0
    while saves_running():
        if time.time() >= end:
            log(f"WARNING: {saves_running()} save(s) still running after {timeout}s - not waiting any longer")
            return False
        if time.time() - said >= 30:
            said = time.time()
            log(f"Waiting for {saves_running()} replay save(s) to finish")
        with _saveLock:
            threads = list(_saveThreads)
        for th in threads:
            th.join(timeout=1)
    return True


def count_frames(rawPath):
    """Frames in a raw capture (non-empty lines)."""
    try:
        with open(rawPath, "rb") as f:
            data = f.read()
    except OSError:
        return 0
    return sum(1 for line in data.split(NEWLINE) if line)


def leftover_captures():
    """Raw captures a previous run never saved: [(SessionID, mapName, StartTimeSTR)]."""
    found = []
    for name in os.listdir(WORK_DIR):
        rawPath = os.path.join(WORK_DIR, name, f"{name}.echoreplay")
        if not SESSION_DIR_RE.match(name) or not os.path.isfile(rawPath):
            continue
        mapName, StartTimeSTR = "", datetime.fromtimestamp(os.path.getmtime(rawPath)).strftime(TIME_FMT)
        try:
            with open(rawPath, "r", encoding="utf-8", errors="replace") as f:
                first = f.readline()
            stamp, _, body = first.partition("\t")
            StartTimeSTR = datetime.fromisoformat(stamp.strip()).strftime(TIME_FMT)
            m = re.search(r'"map_name"\s*:\s*"([^"]+)"', body)
            mapName = m.group(1) if m else ""
        except Exception:
            pass
        found.append((name, mapName, StartTimeSTR))
    return found


# =============================================================================
# Capturing
# =============================================================================

# =============================================================================
# Camera
# =============================================================================

def level_left(forward, was=None):
    """The left of a camera that looks along the unit vector `forward` and has no roll: level, at right angles to it.
    `was`: its left before - kept when the camera looks nearly straight up or down, where left is undefined and
    working it out anew every time would spin the picture."""
    flat = math.hypot(forward[0], forward[2])
    if flat > 0.2 or was is None:
        if flat < 1e-6:
            return (1.0, 0.0, 0.0)
        return (forward[2] / flat, 0.0, -forward[0] / flat)  # up x forward, with up = (0, 1, 0)
    n = math.hypot(was[0], was[2])
    if n < 1e-6:
        return (1.0, 0.0, 0.0)
    l = (was[0] / n, 0.0, was[2] / n)
    if flat > 1e-6:  # towards the exact one as the camera comes off the vertical, hardly at all right at it
        exact = (forward[2] / flat, 0.0, -forward[0] / flat)
        if exact[0] * l[0] + exact[2] * l[2] < 0:
            return l
        k = (flat / 0.2) ** 2
        l = (l[0] + (exact[0] - l[0]) * k, 0.0, l[2] + (exact[2] - l[2]) * k)
        n = math.hypot(l[0], l[2]) or 1.0
        l = (l[0] / n, 0.0, l[2] / n)
    return l


_PITCH_SIN, _PITCH_COS = math.sin(math.radians(CAMERA_MAX_PITCH)), math.cos(math.radians(CAMERA_MAX_PITCH))


def no_steeper(way):
    """The unit vector `way`, tilted no further up or down than CAMERA_MAX_PITCH."""
    if abs(way[1]) <= _PITCH_SIN:
        return way
    flat = math.hypot(way[0], way[2])
    if flat < 1e-6:
        return (0.0, math.copysign(_PITCH_SIN, way[1]), _PITCH_COS)
    k = _PITCH_COS / flat
    return (way[0] * k, math.copysign(_PITCH_SIN, way[1]), way[2] * k)


def turned(way, want, share, most):
    """The unit vector `way` turned towards `want` by `share` of the way there, by `most` radians at most - as a
    camera on a tripod turns: round (pan) and up or down (tilt) each for itself, never steeper than
    CAMERA_MAX_PITCH. (Turned the shortest way, a camera looking steeply up would go over the top and its picture
    would spin; held back from that it would not get round at all.)"""
    limit = math.radians(CAMERA_MAX_PITCH)
    pan, tilt = math.atan2(way[0], way[2]), math.asin(max(-1.0, min(1.0, way[1])))
    dpan = (math.atan2(want[0], want[2]) - pan + math.pi) % (2.0 * math.pi) - math.pi
    dtilt = max(-limit, min(limit, math.asin(max(-1.0, min(1.0, want[1]))))) - tilt
    if math.hypot(want[0], want[2]) < 1e-6:
        dpan = 0.0  # (straight up or down: any heading will do - the one it has)
    step = math.hypot(dpan, dtilt) * share
    if step > most > 0.0:
        share *= most / step
    pan, tilt = pan + dpan * share, max(-limit, min(limit, tilt + dtilt * share))
    return (math.sin(pan) * math.cos(tilt), math.sin(tilt), math.cos(pan) * math.cos(tilt))


def look_quat(pos, target, left=None):
    """(qx, qy, qz, qw) for /camera_transform: a level camera at `pos` looking at `target`. The game's axes are
    x = left, y = up, z = forward (identity looks along +z; checked live by reading vr_forward back from /session).
    `left`: see level_left."""
    f = [target[i] - pos[i] for i in range(3)]
    n = (f[0] ** 2 + f[1] ** 2 + f[2] ** 2) ** 0.5
    if n < 1e-6:
        return 0.0, 0.0, 0.0, 1.0
    f = [v / n for v in f]
    l = level_left(f, left)
    u = [f[1] * l[2] - f[2] * l[1], f[2] * l[0] - f[0] * l[2], f[0] * l[1] - f[1] * l[0]]  # forward x left
    m = ((l[0], u[0], f[0]), (l[1], u[1], f[1]), (l[2], u[2], f[2]))  # columns: where x, y, z end up
    tr = m[0][0] + m[1][1] + m[2][2]
    if tr > 0:
        s = (tr + 1.0) ** 0.5 * 2
        return (m[2][1] - m[1][2]) / s, (m[0][2] - m[2][0]) / s, (m[1][0] - m[0][1]) / s, s / 4
    if m[0][0] > m[1][1] and m[0][0] > m[2][2]:
        s = (1.0 + m[0][0] - m[1][1] - m[2][2]) ** 0.5 * 2
        return s / 4, (m[0][1] + m[1][0]) / s, (m[0][2] + m[2][0]) / s, (m[2][1] - m[1][2]) / s
    if m[1][1] > m[2][2]:
        s = (1.0 + m[1][1] - m[0][0] - m[2][2]) ** 0.5 * 2
        return (m[0][1] + m[1][0]) / s, s / 4, (m[1][2] + m[2][1]) / s, (m[0][2] - m[2][0]) / s
    s = (1.0 + m[2][2] - m[0][0] - m[1][1]) ** 0.5 * 2
    return (m[0][2] + m[2][0]) / s, (m[1][2] + m[2][1]) / s, s / 4, (m[1][0] - m[0][1]) / s


def way_towards(a, b):
    """The unit vector from a towards b, or None when they are the same point."""
    d = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    n = (d[0] ** 2 + d[1] ** 2 + d[2] ** 2) ** 0.5
    return (d[0] / n, d[1] / n, d[2] / n) if n > 1e-6 else None


def players_place(frame, shots=False):
    """Where a /session frame's players (blue and orange) are: "room" (most of them in the celebration room), "play"
    (two or more players and at least one of them in the map), "wait" (nobody in the map: everybody is in the war
    rooms - before the match, between rounds) or None (nobody there). Returns (place, number of players).
    `shots`: the celebration room shots are on. Then players anywhere in that room count (they do not stay in front
    of the scoreboard), and so does a room everybody has left the match from: the scoreboard is still there."""
    heads, listed = heads_there(frame)
    if not heads:
        return ("room" if shots else None), listed
    inRoom = sum(all(lo <= pos[i] <= hi for i, (lo, hi) in enumerate(ROOM_BOX)) for pos in heads)
    if inRoom >= max(1, len(heads) * 0.6):
        return "room", listed
    if shots:
        near = sum(sum((pos[i] - ROOM_CENTRE[i]) ** 2 for i in range(3)) ** 0.5 < ROOM_NEAR for pos in heads)
        if near >= max(1, len(heads) * 0.5):
            return "room", listed
    inMap = sum((pos[0] ** 2 + pos[1] ** 2 + pos[2] ** 2) ** 0.5 < MAP_RADIUS for pos in heads)
    if inMap == 0:
        return "wait", listed
    if listed >= 2:
        return "play", listed
    return None, listed


def not_loaded(p):
    """A player the game lists before it has loaded in: its head at exactly 0, 0, 0 (the same test as
    camera_director.not_loaded - that module may be missing). The hands are there too, until the last frame or two
    before it appears in its war room: then they are already where its arms hold them, round a head still at 0, 0, 0
    (99E02AD5, 2026-11-12: two such frames)."""
    v = (p.get("head") or {}).get("position")
    return isinstance(v, list) and len(v) == 3 and not any(v)


def heads_there(frame):
    """(where the heads of a /session frame's players are, how many players it lists). A player that has not loaded
    in yet is listed, at exactly 0, 0, 0 - the middle of the map, where it is not: it has no place. (A2A5A526,
    2026-11-12: one such player for 24 s before the match, the other in its war room. Taken for a player in the map,
    it kept the camera out of the war room, and the game's follow view of it is inside the map's geometry: black.)"""
    heads, listed = [], 0
    for team in (frame.get("teams") or [])[:2]:
        for p in team.get("players") or []:
            pos = (p.get("head") or {}).get("position")
            if isinstance(pos, list) and len(pos) == 3:
                listed += 1
                if not not_loaded(p):
                    heads.append(pos)
    return heads, listed


class CameraLink:
    """Sends a slot's game the camera it should show, on its own thread so that a camera request never holds up a
    frame of the recording.

    The capture thread says what is wanted: show() a pose - where the camera is and how it moves, what it looks at
    and how that moves - or ask() a single request (a camera mode, the overlay). The thread turns poses into
    /camera_transform requests on CAMERA_CONNECTIONS connections in turn, about two for every frame of the game
    (it takes one to two of its frames to answer a request, so one connection alone reaches every second frame
    only). The moments the game's answers come are the moments its frames begin; each request is worked out for
    the middle of the frame it will be used in, so the camera moves evenly from frame to frame whatever the timing
    of the requests. A correction between two poses is taken up over CAMERA_EASE seconds instead of at once."""

    def __init__(self, slot):
        self.slot = slot
        self.pose = None        # wanted: (position, its velocity, point looked at, its velocity, fovy, camera id, time)
        self.requests = []      # single requests (path, payload) to send first, in order, one at a time
        self.asked = None       # the single request that is on its way
        self.thread = None
        self.stopped = False
        self.mode = None        # the camera mode the game last accepted
        self.fails = 0          # failed requests in a row, counted at most once a second
        self.failAt = 0.0
        self.retryAt = 0.0      # nothing is sent before this time (after a failure)
        self.frame = 1.0 / 60   # the game's frame time, from the gaps between its answers
        self.gaps = []
        self.answerAt = None    # when the game last answered = when one of its frames began
        self.sendAt = 0.0       # when the next request is due
        self.sends = 0
        # the camera as last worked out
        self.cut = None         # camera id of the pose it shows: a new id is a cut, not a move
        self.at = None          # position
        self.way = None         # the way it looks (unit vector)
        self.left = None        # its left, kept so the picture does not spin when it looks straight up or down
        self.fovy = None
        self.forFrame = 0.0     # the time of the game's frame it was worked out for
        self.sent = None        # the last /camera_transform, and when
        self.sentAt = 0.0

    # ---- what the capture thread says ----------------------------------------------------------------

    def show(self, pose):
        self.pose = pose
        self.start()

    def release(self):
        """Stop sending poses (the camera stays as it is, or is given to one of the game's own modes with ask())."""
        self.pose = None

    def ask(self, path, payload):
        self.requests.append((path, payload))
        self.start()

    def asking(self, path):
        """Such a request is waiting or on its way."""
        on = self.asked
        return (on is not None and on[0] == path) or any(r[0] == path for r in list(self.requests))

    def start(self):
        if self.thread is None and not self.stopped:
            self.thread = threading.Thread(target=self.run, name=f"camera-{self.slot.index + 1}", daemon=True)
            self.thread.start()

    def stop(self):
        self.stopped = True

    # ---- what is sent ----------------------------------------------------------------------------------

    def next(self, now):
        """The request to send now, or None: a single request first (one at a time, so they stay in order), then -
        once the game has the camera in "api" mode - the camera for the frame this request will reach."""
        if self.asked is not None:
            return None
        if self.requests:
            self.asked = self.requests.pop(0)
            return self.asked
        pose = self.pose
        if pose is None:
            return None
        if self.mode != "api":
            self.asked = ("/camera_mode", {"mode": "api"})
            return self.asked
        payload = self.work_out(pose, now)
        if payload == self.sent and now - self.sentAt < ROOM_REPOST:
            return None  # unchanged (the same frame of the game, or a camera that stands still): not sent again yet
        self.sent, self.sentAt = payload, now
        return ("/camera_transform", payload)

    def work_out(self, pose, now):
        """The /camera_transform for the frame of the game that a request sent now will be used in."""
        pos, vel, focus, fvel, fovy, cut, stamp = pose
        begins = now
        if self.answerAt is not None and now - self.answerAt < 1.0:
            begins = self.answerAt + math.ceil((now - self.answerAt) / self.frame) * self.frame
        when = begins + self.frame / 2
        # (a pose older than CAMERA_RUN_ON: the capture has stalled - the camera does not fly on blind)
        ahead = min(CAMERA_RUN_ON, max(0.0, when - stamp))
        wantAt = (pos[0] + vel[0] * ahead, pos[1] + vel[1] * ahead, pos[2] + vel[2] * ahead)
        wantLook = (focus[0] + fvel[0] * ahead, focus[1] + fvel[1] * ahead, focus[2] + fvel[2] * ahead)
        if (cut != self.cut or self.at is None or self.way is None
                or sum((wantAt[i] - self.at[i]) ** 2 for i in range(3)) > CAMERA_SNAP ** 2):
            self.cut, self.at, self.fovy, self.left = cut, wantAt, fovy, None
            self.way = no_steeper(way_towards(wantAt, wantLook) or (0.0, 0.0, 1.0))
        else:
            # Where it is: move as the pose says it moves, and take up the rest of the way to where the pose says
            # it is bit by bit - steady motion is followed without lag, a correction never shows as a jump.
            # Where it looks: turned towards what it should look at over CAMERA_TURN seconds, so a player darting
            # across the picture is caught up with, not snapped to. The clock is the game's frames, not ours: two
            # requests for the same frame are the same.
            dt = min(0.1, max(0.0, when - self.forFrame))
            a = 1.0 - math.exp(-dt / CAMERA_EASE)
            self.at = tuple(self.at[i] + vel[i] * dt + (wantAt[i] - self.at[i] - vel[i] * dt) * a for i in range(3))
            want = way_towards(self.at, wantLook)
            if want is not None:
                share = 1.0 - math.exp(-dt / CAMERA_TURN)
                if CAMERA_DEAD > 0.0:
                    # A calm operator: while what it looks at stays within CAMERA_DEAD of the middle of its picture
                    # it does not turn at all (a player stepping from side to side is not followed), and beyond
                    # that only as far as brings it back to that edge.
                    c = max(-1.0, min(1.0, sum(self.way[i] * want[i] for i in range(3))))
                    off = math.degrees(math.acos(c))
                    share = share * max(0.0, off - CAMERA_DEAD) / off if off > 1e-6 else 0.0
                self.way = turned(self.way, want, share, math.radians(CAMERA_MAX_TURN) * dt)
            self.fovy += (fovy - self.fovy) * (1.0 - math.exp(-dt / CAMERA_ZOOM_TAU))
        # The clock of the game's frames is an estimate, and sets itself again when the game's frame rate changes:
        # a request may then be for a moment before the last one's. The camera does not go back for it - the time
        # between would be counted twice (seen in two replays of 2026-11-12 recorded partly at 10 frames a second:
        # one update each that turned at 96 and 126 degrees a second by this clock).
        if when > self.forFrame or when < self.forFrame - 1.0:
            self.forFrame = when
        self.left = level_left(self.way, self.left)
        point = (self.at[0] + self.way[0], self.at[1] + self.way[1], self.at[2] + self.way[2])
        qx, qy, qz, qw = look_quat(self.at, point, self.left)
        return {"px": round(self.at[0], 3), "py": round(self.at[1], 3), "pz": round(self.at[2], 3),
                "qx": round(qx, 5), "qy": round(qy, 5), "qz": round(qz, 5), "qw": round(qw, 5),
                "fovy": round(self.fovy, 3)}

    def answered(self, what, ok, at, why=""):
        """The game's answer to a request has come (or has not: ok False)."""
        path, payload = what
        if what is self.asked:
            self.asked = None
        if ok:
            self.fails = 0
            self.slot.camTaken = True
            if path == "/camera_mode":
                self.mode = payload.get("mode")
                self.at = None  # whatever the camera did meanwhile: the next pose starts where it says
            elif path == "/ui_visibility":
                self.slot.uiHidden = not payload.get("enabled")
            if self.answerAt is None or at - self.answerAt > 0.004:  # (answers of one frame come together)
                if self.answerAt is not None and at - self.answerAt < 0.5:
                    self.gaps.append(at - self.answerAt)
                    del self.gaps[:-31]
                    self.frame = min(0.1, max(1.0 / 240, sorted(self.gaps)[len(self.gaps) // 2]))
                self.answerAt = at
            return
        if path == "/camera_transform":
            self.sent = None
        if path == "/ui_visibility":
            return  # asked again by the caller: no reason to give the camera up
        if at - self.failAt >= 1.0:
            # The API drops for a few seconds at level changes and between matches: wait longer after each failure
            # in a row (2, 4, 8 ... 30 s) and only give the camera up for this game after CAMERA_MAX_FAILS of them.
            self.fails += 1
            self.failAt = at
            self.retryAt = at + min(30, 2 ** self.fails)
            if self.fails in (1, CAMERA_MAX_FAILS):
                self.slot.log(f"Camera request {path} failed ({why})"
                              + (f" - {CAMERA_MAX_FAILS} in a row: leaving this game's camera alone from now on"
                                 if self.fails >= CAMERA_MAX_FAILS else " - trying again shortly"))

    # ---- the thread ------------------------------------------------------------------------------------

    def run(self):
        # connection, the request it is waiting for an answer to, when that was sent
        conns = [[None, None, 0.0] for _ in range(CAMERA_CONNECTIONS)]
        errors = 0
        try:
            while not self.stopped and not stopEvent.is_set():
                try:
                    self.pump(conns)
                except Exception:
                    errors += 1
                    if errors == 1:
                        log_error(f"{self.slot.tag} camera sender")
                    if errors >= 20:
                        self.slot.log("Camera sender stopped for this game after 20 errors")
                        self.stopped = True
                    time.sleep(0.2)
        finally:
            for c in conns:
                if c[0] is not None:
                    c[0].close()

    def pump(self, conns):
        """Take in the answers that have come, then send the next request when it is due."""
        now = time.time()
        waiting = [c for c in conns if c[1] is not None]
        idle = self.pose is None and not self.requests
        pause = 0.05 if idle else max(0.0, min(0.05, self.sendAt - now))
        if waiting:
            socks = [c[0].sock for c in waiting if c[0].sock is not None]
            try:
                ready = select.select(socks, [], [], pause)[0] if socks else []
            except (OSError, ValueError):
                ready = socks  # one of them was closed: reading says which
            at = time.time()
            for c in waiting:
                if c[0].sock is None or c[0].sock in ready:
                    what, c[1] = c[1], None
                    try:
                        reply = c[0].getresponse()
                        reply.read()
                        self.answered(what, reply.status == 200, at, f"HTTP {reply.status}")
                    except (OSError, http.client.HTTPException) as e:
                        c[0].close()
                        self.answered(what, False, at, repr(e))
                elif at - c[2] > CAMERA_TIMEOUT:
                    what, c[1] = c[1], None
                    c[0].close()
                    self.answered(what, False, at, "no answer")
        elif pause > 0:
            time.sleep(pause)
        now = time.time()
        if now < self.sendAt:
            return
        if now < self.retryAt or self.fails >= CAMERA_MAX_FAILS:
            self.sendAt = now + 0.05  # nothing may be sent for now: look again shortly
            return
        free = next((c for c in conns if c[1] is None), None)
        if free is None:
            self.sendAt = now + 0.002  # every connection is waiting for its answer
            return
        gap = max(0.008, self.frame / 2)
        self.sendAt = self.sendAt + gap if now - self.sendAt < gap else now + gap
        what = self.next(now)
        if what is None:
            return
        try:
            if free[0] is None or free[0].port != self.slot.port or now - free[2] > 1.0:
                # (also one that has stood idle: the game may have closed it meanwhile)
                if free[0] is not None:
                    free[0].close()
                free[0] = http.client.HTTPConnection("127.0.0.1", self.slot.port, timeout=CAMERA_TIMEOUT)
            free[0].request("POST", what[0], body=json.dumps(what[1]), headers={"Content-Type": "application/json"})
            free[1], free[2] = what, now
            self.sends += 1
        except (OSError, http.client.HTTPException) as e:
            free[0].close()
            self.answered(what, False, now, repr(e))


_cameraSetting = [0.0, None]  # when the settings file was last looked at for "camera", and its modification time then


def camera_setting(now):
    """Looks at the settings file's camera keys again every few seconds, so that the camera can be taken from the
    director (or given to it) without a restart and in the middle of a match: set "camera" to "room" or "game" in
    APICapture.settings.json - or clear the box in the window - and a game whose camera is ours goes to the game's
    own follow view within seconds (the game never takes its camera back by itself)."""
    global CAMERA
    if now - _cameraSetting[0] < 5.0:
        return
    _cameraSetting[0] = now
    try:
        mtime = os.path.getmtime(SETTINGS_FILE)
        if mtime == _cameraSetting[1]:
            return
        _cameraSetting[1] = mtime
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            settings = json.load(f)
        value = settings.get("camera")
    except (OSError, ValueError, AttributeError):
        return
    if value in ("director", "room", "game") and value != CAMERA:
        log(f'Camera setting changed in the settings file: "{CAMERA}" -> "{value}"')
        CAMERA = value
    for key, name in CAMERA_PARTS:
        if isinstance(settings.get(key), bool) and settings[key] != globals()[name]:
            log(f'Camera setting changed in the settings file: "{key}" is now {"on" if settings[key] else "off"}')
            globals()[name] = settings[key]


_cameraChecking = [False]  # a look at the settings file is under way on its own thread (camera_setting_soon)


def camera_setting_soon(now):
    """camera_setting() for the capture loop: on a thread of its own. The settings file is beside the recorder, on
    a network share, and asking the share about a file takes seconds at times (see log()): the look every 5 s froze
    the recording, and with it the camera, about three times a minute in the busy matches of 2026-11-13."""
    if now - _cameraSetting[0] < 5.0 or _cameraChecking[0]:
        return
    _cameraChecking[0] = True

    def look():
        try:
            camera_setting(now)
        finally:
            _cameraChecking[0] = False
    threading.Thread(target=look, name="camera-setting", daemon=True).start()


def follow_view(slot, link, count, now, frame=None):
    """Give the camera to the game's own follow view (a third-person view of a player that the game moves itself),
    and move it on to the next player every FOLLOW_SWITCH seconds. Which player a number is cannot be chosen (it
    is neither the place in /session nor the playerid), so this is only for when any player will do.
    A number may be a player that is not there (see heads_there): when the game's camera (`frame`: where /session
    says it is) is FOLLOW_ASTRAY from every player there is, the view is with nobody and goes on to the next number
    after FOLLOW_SETTLE seconds - at most once round all the numbers, then it waits for FOLLOW_SWITCH again."""
    link.release()
    astray = False
    if frame is not None and link.mode == "follow" and not link.asking("/camera_mode"):
        cam = (frame.get("player") or {}).get("vr_position")
        heads = heads_there(frame)[0]
        if isinstance(cam, list) and len(cam) == 3 and heads:
            if min(sum((cam[i] - h[i]) ** 2 for i in range(3)) for h in heads) <= FOLLOW_ASTRAY ** 2:
                slot.followAstray = 0
            else:
                astray = now - slot.followAt >= FOLLOW_SETTLE and slot.followAstray < max(1, count)
    if (link.mode != "follow" and not link.asking("/camera_mode")) or now - slot.followAt >= FOLLOW_SWITCH or astray:
        if link.mode != "follow":
            slot.followSince = now
        slot.followAstray = slot.followAstray + 1 if astray else 0
        slot.followNum, slot.followAt = (slot.followNum + 1) % max(1, count), now
        link.ask("/camera_mode", {"mode": "follow", "num": slot.followNum})


def room_camera_tick(slot, t, body, now):
    """Called from capture() every CAMERA_TICK_EVERY frames with the frame just recorded: decides what this game
    shows. Players in the celebration room -> ROOM_SHOTS. With CAMERA "director": everybody in the war rooms -> the
    game's follow view (it is with a player, wherever that player is); in play -> the camera director. A game whose
    camera is ours but has no director (CAMERA "room", or the director failed) gets the follow view in play."""
    try:
        frame = json.loads(body)
    except ValueError:
        return
    place, count = players_place(frame, slot.roomSince is not None)
    if count or slot.roomSince is None:
        slot.matchPlayers = count  # (in the room it stays what it was when the players leave: OBS keeps the scores on)
    if not CAMERA_ROOM:
        # The celebration room shots are switched off: none are begun, and any that are on end now. The players
        # there are then like players in a war room: the director's camera goes with them (the game's follow view).
        if slot.roomSince is not None:
            slot.roomSince = slot.roomGone = None
            slot.roomLeftAt = now
        if place == "room":
            place = "wait"
    if slot.cam is None:
        slot.cam = CameraLink(slot)
    link = slot.cam
    if CAMERA == "game":
        # (only reached when the setting was changed while this game's camera was ours: the game's follow view)
        if slot.director:
            slot.director = None
        if slot.uiHidden and now - slot.uiAskAt >= 2.0 and not link.asking("/ui_visibility"):
            slot.uiAskAt = now
            link.ask("/ui_visibility", {"enabled": True})
        slot.roomSince = slot.roomGone = None
        follow_view(slot, link, count, now, frame)
        return

    # Is the game's camera where it was put? (/session carries where it is.) Says so once in the log, and hands
    # the camera over again if the game has taken it somewhere else. The frame is a little older than the camera
    # last sent, so a camera that is flying may be further off than one that stands.
    cam = (frame.get("player") or {}).get("vr_position")
    pose = link.pose
    if link.mode == "api" and pose is not None and link.at is not None and isinstance(cam, list) and len(cam) == 3:
        off = ((cam[0] - link.at[0]) ** 2 + (cam[1] - link.at[1]) ** 2 + (cam[2] - link.at[2]) ** 2) ** 0.5
        if off <= 4.0 + 0.5 * (pose[1][0] ** 2 + pose[1][1] ** 2 + pose[1][2] ** 2) ** 0.5:
            slot.camOffSince = None
            if off < 1.5 and not slot.camSeen:
                slot.camSeen = True
                slot.log(f"Camera confirmed: the game shows it where it was put ({off:.2f} m off; the game draws a "
                         f"frame every {1000 * link.frame:.0f} ms)")
        else:
            slot.camOffSince = slot.camOffSince or now
            if now - slot.camOffSince > 2.0 and now - slot.camAskAt > 10.0:
                slot.camAskAt = now
                link.mode = None  # the mode is sent again before the next pose
                slot.log(f"The game's camera is {off:.0f} m from where it was put - handing it over again")
    else:
        slot.camOffSince = None

    if (slot.uiHidden and place != "room" and slot.roomSince is None and now - slot.uiAskAt >= 2.0
            and not link.asking("/ui_visibility")):
        slot.uiAskAt = now  # out of the room: the overlay comes back (asked again until the game has done it)
        link.ask("/ui_visibility", {"enabled": True})
    if place == "room":
        slot.roomGone = None
    elif slot.roomSince is not None:
        # Not in the room in this frame. A frame or two like that happen while players leave the match, so it only
        # counts after ROOM_LEFT_AFTER seconds; until then the room shot stays as it is.
        slot.roomGone = slot.roomGone or now
        if now - slot.roomGone < ROOM_LEFT_AFTER:
            return
        # The game went on after the room (players put back in the map, or into another match). The room camera
        # would show an empty room: the game's follow view until the director (if there is one) has something.
        slot.roomSince = slot.roomGone = None
        slot.roomLeftAt = now
        slot.followAt = 0.0
        follow_view(slot, link, count, now, frame)

    if place == "room":
        if slot.roomSince is None:
            if t.frames < ROOM_MIN_PLAY * FRAMERATE:
                return  # joined at the very end, or not this match's end: leave the camera as it is
            if now - slot.roomLeftAt < ROOM_AGAIN_AFTER:
                return  # the room shots just ended: a straggler still in the room doesn't start them again
            slot.roomSince = now
            slot.log("Celebration room - camera on the players and the scoreboard")
            if ROOM_HIDE_UI:
                link.ask("/ui_visibility", {"enabled": False})
            if slot.director:
                slot.director.lost()  # its shot is gone: it starts a new one if play goes on
        shot = max(i for i, s in enumerate(ROOM_SHOTS) if now - slot.roomSince >= s[0])
        _, pos, target, fovy = ROOM_SHOTS[shot]
        still = (0.0, 0.0, 0.0)
        link.show((pos, still, target, still, fovy, ("room", shot), now))
        return

    directing = CAMERA == "director" and camera_director is not None and slot.director is not False
    if not directing and slot.director:
        slot.director = None  # (the setting was changed: a new one if it is changed back)
    if place == "wait" and directing and CAMERA_WAR_ROOMS:
        # Everybody is in the war rooms (before the match, between rounds): the map is empty - be with the players.
        slot.waitSince = slot.waitSince or now
        if now - slot.waitSince >= WAIT_AFTER:
            if slot.director:
                slot.director.lost()
            # A camera of the recorder's own in the war room, standing still and holding its players - where the
            # director knows the room and a place in it; else the game's follow view of one player.
            pose = None
            if CAMERA_WAR_OWN:
                if slot.director is None:
                    slot.director = camera_director.Director(slot.log)
                    slot.log("Camera director on: trailing the player worth watching")
                try:
                    pose = slot.director.war_room(frame, now)
                except Exception:
                    slot.director = False  # (the follow view from here on, in the war rooms and in play)
                    log_error(f"{slot.tag} camera director in the war rooms - switched off for this game")
            if now - slot.warLogAt > 60:
                slot.warLogAt = now
                slot.log("Everybody is in the war rooms - camera with the players there (" +
                         ("the recorder's own, standing still)" if pose is not None else "the game's follow view)"))
            if pose is not None:
                link.show(pose)
            else:
                follow_view(slot, link, count, now, frame)
        return
    if slot.waitSince is not None:
        # Out of the war rooms: the follow view stays on its player while the round begins. (7C2E5788, 2026-11-12:
        # it was moved on to the next player a second into the round, and 0.3 s later the director had its first
        # view - two cuts in a third of a second.)
        slot.followAt = now
    slot.waitSince = None
    if place != "play":
        return
    if directing:
        if slot.director is None:
            slot.director = camera_director.Director(slot.log)
            slot.log("Camera director on: trailing the player worth watching")
        try:
            slot.director.fixed = CAMERA_FIXED
            slot.director.behind = CAMERA_BEHIND
            slot.director.tick(frame, now)
        except Exception:
            slot.director = False  # from here on the follow view below keeps the picture moving
            slot.followAt = 0.0
            log_error(f"{slot.tag} camera director - switched off for this game")
            return
        if slot.director.pose is not None:
            slot.noPoseSince = None
            if slot.followPlay and now - slot.followSince < FOLLOW_MIN:
                follow_view(slot, link, count, now, frame)  # the follow view it fell back on has only just come on
            else:
                slot.followPlay = False
                link.show(slot.director.pose)
        elif slot.director.follow:
            # Nobody to aim at (a round has just begun, nobody has flown far enough yet): the game's follow view -
            # at once when the camera is in it already or has no place, else only after FOLLOW_AFTER seconds, so
            # that a moment without a view does not flick the picture to another camera and back.
            slot.noPoseSince = slot.noPoseSince or now
            if not slot.camTaken and link.mode is None and not link.asking("/camera_mode"):
                pass  # joined in the middle of play: the game's own camera stays on until there is something to show
            elif link.mode != "api" or link.pose is None or now - slot.noPoseSince >= FOLLOW_AFTER:
                if link.mode == "api" and link.pose is not None:
                    slot.followPlay = True  # fallen back on in the middle of play (not come from the war rooms)
                follow_view(slot, link, count, now, frame)
    elif slot.camTaken:
        follow_view(slot, link, count, now, frame)


def record(slot, t, r):
    """Capture match `t` with the slot's game, which has just landed in it. Returns capture()'s result."""
    rawDir = os.path.join(WORK_DIR, t.sid)
    os.makedirs(rawDir, exist_ok=True)
    try:
        learn_own_name(json.loads(r.content).get("client_name"))
    except (ValueError, AttributeError):
        pass
    if not t.frames:
        # t.startTimeStr (the replay's name) is set by capture() from the first frame's own timestamp, so a capture
        # resumed after a restart (leftover_captures reads that same first line) saves under exactly the same name
        try:
            t.mapName = json.loads(r.content).get("map_name") or ""
        except (ValueError, AttributeError):
            pass
        slot.log(f"GAME STARTED {t.sid} ({t.mapName})")
    else:
        slot.log(f"Resuming capture of {t.sid}")
    slot.track = t
    with open(os.path.join(rawDir, f"{t.sid}.echoreplay"), "ab") as f:
        return capture(slot, t, r, f)


lastMatchEnd = {}  # slot index -> when that slot's match was last seen to end (see KICK_WINDOW)
jumpedInto = {}    # SessionID -> index of the slot whose finished game went on into that match (see TAKEOVER_CONFIRM)


dispatchers = []   # the running Dispatcher (a list so capture() can reach its slots, see other_slot_busy)


def other_slot_busy(slot):
    """True if another slot has a match: recording it, joining it or relaunching into it."""
    return any(s is not slot and s.sessionId for d in list(dispatchers) for s in list(d.slots))


def room_since(body, since, now):
    """When the players in this /session frame reached the celebration room: `since` if they were already there, `now`
    if they just arrived, None if they are in play. (A frame that can't be read or shows nobody changes nothing.)"""
    try:
        place, _ = players_place(json.loads(body))
    except (ValueError, AttributeError, TypeError):
        return since
    if place == "room":
        return since or now
    return None if place == "play" else since


def other_match_ended_near(slot, when):
    """True if another slot's match ended within KICK_WINDOW seconds of `when`."""
    return any(index != slot.index and abs(ended - when) <= KICK_WINDOW for index, ended in list(lastMatchEnd.items()))


def capture(slot, t, r, f):
    """Append frames until the game leaves the match.
    Returns (outcome, kind, detail, since): outcome "finished" (match over), "interrupted" (match still
    running: relaunch and continue) or "stopped" (Ctrl+C); kind "ended", "dropped" (back in the lobby or
    in another match), "stalled" (API unreachable, game still running), "kicked" (API lost as another
    slot's match ended), "crashed" or "stopped";
    since = when the problem started."""
    sid = t.sid
    frames = 0
    nextFrame = time.time()
    downSince = awaySince = None
    roomAt = None  # when this match's players reached the celebration room (see ROOM_CLOSE_AFTER)
    lastBody = None
    lastChange = time.time()
    state = "match"
    if t.frames:
        f.write(NEWLINE)  # resuming: a blank line marks the gap left by the relaunch
    try:
        while not stopEvent.is_set():
            now = time.time()
            body = r.content if state == "match" else None
            current = session_id_of(body)
            if state == "match" and current in (None, sid):
                slot.set_status("recording")
                if downSince is not None and now - downSince >= 5:
                    slot.log(f"API answering again after {int(now - downSince)}s - no relaunch needed")
                downSince = awaySince = None
                if body != lastBody:
                    lastBody, lastChange = body, now
                elif now - lastChange >= STALE_TIMEOUT:
                    return "interrupted", "crashed", f"game frozen, no change for {int(now - lastChange)}s", now
                stamp = datetime.now()
                if t.startTimeStr is None:
                    t.startTimeStr = stamp.strftime(TIME_FMT)  # names the replay: the first frame's own time
                f.write(f"{stamp}\t".encode() + body + NEWLINE)
                frames += 1
                t.frames += 1
                slot.framesTotal += 1
                if frames % PRINT_EVERY == 0:
                    f.flush()
                    slot.log(f"Capturing {sid[:8]} - frame {t.frames}")
                camera_setting_soon(now)
                if (CAMERA != "game" or slot.camTaken) and not slot.camOff and frames % CAMERA_TICK_EVERY == 0:
                    try:
                        room_camera_tick(slot, t, body, now)
                    except Exception:  # the camera must never cost a recording
                        slot.camOff = True
                        log_error(f"{slot.tag} camera - left alone for the rest of this game")
                        if slot.cam is not None and slot.camTaken:
                            slot.cam.release()  # ... but not standing still: the game's own follow view
                            slot.cam.ask("/camera_mode", {"mode": "follow", "num": 0})
                if (ROOM_CLOSE_AFTER > 0 and frames % ROOM_CHECK_EVERY == 0
                        and t.frames >= ROOM_MIN_PLAY * FRAMERATE):
                    roomAt = room_since(body, roomAt, now)
                    if roomAt is not None and now - roomAt >= ROOM_CLOSE_AFTER and other_slot_busy(slot):
                        slot.log(f"Match over ({int(now - roomAt)}s in the celebration room) - closing this game now, "
                                 f"before it queues again and knocks out the game of another view")
                        lastMatchEnd[slot.index] = now
                        return "finished", "ended", EARLY_CLOSE, now
                nextFrame += 1 / FRAMERATE
                delay = nextFrame - time.time()
                if delay > 0:
                    time.sleep(delay)
                elif delay < -1:
                    nextFrame = time.time()  # fell far behind (API stall) - don't burst to catch up
            else:
                # Not in our match right now. Only call it over when the match list agrees; until the
                # grace runs out it's treated as a blip (level transition, hiccup).
                if state == "down":
                    awaySince = None
                    if downSince is None:
                        slot.log(f"API not answering - waiting up to {API_DOWN_GRACE}s while the game stays alive")
                    downSince = since = downSince or now
                    crashed = slot.crash_reason()
                    if crashed:
                        return "interrupted", "crashed", crashed, now
                    grace, kind, what = API_DOWN_GRACE, "stalled", "API unreachable"
                    slot.set_status("stalled")
                else:
                    downSince = None
                    awaySince = since = awaySince or now
                    grace, kind = NO_MATCH_GRACE, "dropped"
                    what = f"in another match ({current})" if state == "match" else "back in the lobby"
                    slot.set_status("in another match" if state == "match" else "in lobby")
                hit = slot.screen_error()
                if hit:
                    slot.log(f'Screen shows "{hit}" - force closing the game')
                    if matchList.is_over(sid):
                        lastMatchEnd[slot.index] = now
                        return "finished", "ended", "screen error (match over)", now
                    return "interrupted", "screen error", f'screen shows "{hit}"', now
                if matchList.is_over(sid):
                    lastMatchEnd[slot.index] = now
                    return "finished", "ended", "match over", now
                if (state == "down" and now - since >= TAKEOVER_CONFIRM
                        and jumpedInto.get(sid) not in (None, slot.index)):
                    return ("interrupted", "kicked",
                            f"API lost as another slot's finished game joined this match, down for {int(now - since)}s"
                            f" - that game takes over", since)
                if state == "down" and now - since >= KICK_CONFIRM:
                    if other_match_ended_near(slot, since):
                        return ("interrupted", "kicked",
                                f"API lost as another slot's match ended, down for {int(now - since)}s", since)
                    # Measured on the 2026-11-04..06 log: all 20 lost captures had this line in their game log and none
                    # of 72 API outages ever recovered, so waiting out API_DOWN_GRACE only lost footage.
                    if slot.saw_disconnect():
                        return ("interrupted", "disconnected",
                                f"game log says the matchmaker disconnected, API down for {int(now - since)}s", since)
                if now - since >= grace:
                    return ("interrupted", kind,
                            f"{what} for {int(now - since)}s while the match is still listed", since)
                time.sleep(1)
                nextFrame = time.time()
            # recording: paced (reads ahead when the API is slower than a frame time); otherwise one request at a time
            state, r = slot.get_session_paced() if state == "match" and current in (None, sid) else slot.get_session()
        return "stopped", "stopped", "script stopped", time.time()
    finally:
        slot.drop_pipe()
        f.flush()
        if slot.cam is not None:
            slot.cam.release()  # nothing to aim at while this game is not in the match (the camera stays as it is)
            if slot.cam.sends:
                gaps = sorted(slot.cam.gaps) or [slot.cam.frame]
                slot.log(f"Camera: {slot.cam.sends} requests sent so far; the game draws a frame every "
                         f"{1000 * slot.cam.frame:.0f} ms (its answers came {1000 * gaps[len(gaps) // 10]:.0f}-"
                         f"{1000 * gaps[len(gaps) * 9 // 10]:.0f} ms apart)")
            if slot.director:
                c = slot.director.counts
                slot.log(f"Camera director: {c['subjects']} trail views ({c['turned']} of them had by turning), "
                         f"{c['static']} fixed-camera views ({c['crowd']} for a crowd), {c['cameras']} cuts, "
                         f"{c['nearer']} times nearer for a wall")
                if c["on a player"]:
                    slot.log(f"Camera director: behind its player {100 * c['behind'] / c['on a player']:.0f}% of the time on "
                             f"a player; standing where players have been {100 * c['chase'] / c['on a player']:.0f}% of it "
                             f"(on the player's own path the rest), {c['cut: behind its player']} cuts to a better place")
        slot.log(f"Captured {frames} frames of {sid} this attempt ({t.frames} in total)")


# =============================================================================
# Dispatcher
# =============================================================================

class Track:
    """What the dispatcher knows about one match."""

    def __init__(self, sid):
        self.sid = sid
        self.state = "new"        # new -> active -> interrupted -> active ... -> done
        self.attempts = 0         # launches spent on this match
        self.retryAt = 0.0        # not tried again before this time
        self.lastSlot = None      # slot of the last attempt: relaunches go back to it when it's free
        self.ownSkipLogged = False
        self.lastListed = time.time()
        self.created = None       # when the match was created (from the match list)
        self.frames = 0           # frames captured over all attempts
        self.mapName = ""
        self.startTimeStr = None  # set by the first attempt that got in; names the replay


class Dispatcher:
    def __init__(self, slots):
        self.slots = slots
        dispatchers[:] = [self]       # other_slot_busy() reads the slots through this (views can be added later)
        self.lock = threading.Lock()  # guards tracks, every slot.sessionId and the counters below
        self.tracks = {}              # SessionID -> Track
        self.threads = []
        self.maxActive = len(slots)   # lowered automatically when instances seem to kick each other
        self.userLimit = len(slots)   # "Max spectator views" - can be changed while running
        self.wantedSlots = len(slots)
        self.kickSuspicions = 0
        self.concurrentJoinOK = False
        self.concurrentJoinFails = 0
        self.landedTarget = 0
        self.landedElsewhere = 0
        self.lobbyWarned = False
        self.hold = False             # True = don't start any new capture (an update is waiting for an idle moment)

    # --- helpers, called with self.lock held ---

    def busy(self, sid):
        return any(s.sessionId == sid for s in self.slots)

    def active(self):
        return sum(1 for s in self.slots if s.sessionId)

    def idle(self):
        """Nothing being recorded, nothing waiting to be resumed, nothing being saved (callable from any thread)."""
        with self.lock:
            if any(s.sessionId for s in self.slots):
                return False
            if any(t.state in ("active", "interrupted") for t in self.tracks.values()):
                return False
        return saves_running() == 0 and not leftover_captures()

    def limit(self):
        return min(self.maxActive, self.userLimit)

    def eligible(self, t, label, now):
        if t.state not in ("new", "interrupted") or label is None:
            return False
        if label.get("game_status") in SKIP_STATUSES or not label.get("player_count"):
            return False
        if self.own_account_playing(label):
            if not t.ownSkipLogged:
                t.ownSkipLogged = True
                log(f"Skipping {t.sid}: this account is playing in it (one account in a match twice crashes)")
            return False
        return t.attempts < MAX_ATTEMPTS and now >= t.retryAt

    @staticmethod
    def own_account_playing(label):
        """This account is on blue/orange in that match. (Spectators are listed too - those don't count,
        or the matches we spectate would be skipped.)"""
        if not OWN_NAMES:
            return False
        for p in label.get("players") or []:
            names = {(p.get("display_name") or "").lower(), (p.get("username") or "").lower()}
            if (p.get("team") or "").lower() in ("blue", "orange") and names & OWN_NAMES:
                return True
        return False

    def finish(self, t, why):
        if t.state == "done":
            return
        t.state = "done"
        rawPath = os.path.join(WORK_DIR, t.sid, f"{t.sid}.echoreplay")
        if t.frames or os.path.isfile(rawPath):
            # Stopped while the match carries on: save what there is (nothing is lost if the program never comes back)
            # but keep the raw capture too, so the next start resumes the same match and the whole capture ends up in
            # one replay. (Before, a stop + start mid match left two files, and the later one could replace the earlier.)
            keepRaw = why == "script stopped" and not matchList.is_over(t.sid)
            log(f"{t.sid} done ({why}): {t.frames} frames over {t.attempts} attempt(s), saving"
                + (" (match still running: raw capture kept to resume)" if keepRaw else ""))
            start_save(t.sid, t.mapName, t.startTimeStr or datetime.now().strftime(TIME_FMT), keepRaw)

    def lower_limit(self, limit, why):
        limit = max(1, limit)
        if limit < self.maxActive:
            self.maxActive = limit
            log(f"WARNING: {why}. Recording at most {limit} match(es) at once from now on "
                f"(raise 'Max spectator views' or restart to allow more again).")

    def start(self, slot, t):
        t.state = "active"
        t.attempts += 1
        slot.sessionId = t.sid
        th = threading.Thread(target=self.run, args=(slot, t), daemon=True, name=f"slot{slot.index + 1}")
        self.threads.append(th)
        th.start()

    # --- main thread ---

    def load_leftovers(self):
        """Captures a previous run never saved: resume them if their match is still running, else save them."""
        leftovers = leftover_captures()
        if not leftovers:
            return
        try:
            matchList.refresh()
        except requests.exceptions.RequestException:
            pass  # can't tell whether they're still running -> just save them
        for name, mapName, startTimeStr in leftovers:
            sid = name.upper()
            if matchList.fresh() and not matchList.is_over(sid):
                t = self.tracks[sid] = Track(sid)
                t.state, t.mapName, t.startTimeStr = "interrupted", mapName, startTimeStr
                t.frames = max(1, count_frames(os.path.join(WORK_DIR, name, f"{name}.echoreplay")))
                t.retryAt = time.time() + RELAUNCH_DELAY  # its old game may only just have left the match
                log(f"Unsaved capture {sid} is still being played - will resume it")
            else:
                log(f"Recovering unsaved capture {name}")
                save_replay_safe(name, mapName, startTimeStr)

    def set_user_limit(self, n):
        """'Max spectator views', changed while running. Lowering it lets open views finish their match (no
        recording is cut short); raising it adds views when needed - and overrides an automatic limit."""
        n = max(1, min(MAX_VIEWS, int(n)))
        with self.lock:
            if n == self.userLimit and n <= self.maxActive:
                return  # (setting the same value again clears an automatic limit below it)
            self.userLimit = n
            self.wantedSlots = max(self.wantedSlots, n)
            if n > self.maxActive:
                self.maxActive, self.kickSuspicions, self.concurrentJoinFails = n, 0, 0
            busy = self.active()
        log(f"Max spectator views set to {n}"
            + (f" - {busy - n} open view(s) will close when their match ends" if busy > n else ""))

    def add_slots(self):
        """Create the extra views a raised limit needs (main loop thread)."""
        while len(self.slots) < self.wantedSlots:
            index = max(s.index for s in self.slots) + 1
            slot = Slot(index, SLOT_EXE_NAME.format(index + 1))
            slot.kill()
            if not ensure_exe(slot.exe):
                log(f"Can't add spectator view {index + 1}: {slot.exe} isn't usable")
                self.wantedSlots = len(self.slots)
                return
            slot.port = claim_port()
            with self.lock:
                self.slots.append(slot)
            log(f"Added spectator view {index + 1} ({slot.exe}, port {slot.port})")

    def tick(self):
        self.add_slots()
        matches = matchList.refresh()
        now = time.time()
        waiting = 0
        with self.lock:
            for sid, label in matches.items():
                t = self.tracks.get(sid)
                if t is None:
                    t = self.tracks[sid] = Track(sid)
                t.lastListed = now
                t.created = parse_time(label.get("created_at")) or t.created
            for sid, t in list(self.tracks.items()):
                if t.state == "interrupted" and matchList.is_over(sid):
                    self.finish(t, "match over")
                elif t.state == "interrupted" and t.attempts >= MAX_ATTEMPTS:
                    self.finish(t, f"gave up after {t.attempts} attempts")
                elif t.state in ("new", "done") and now - t.lastListed > FORGET_AFTER:
                    del self.tracks[sid]
            ready = [] if self.hold else [t for t in self.tracks.values() if self.eligible(t, matches.get(t.sid), now)]
            # Resume interrupted captures first, then the newest matches (most of the match left to record)
            oldest = datetime.min.replace(tzinfo=timezone.utc)
            ready.sort(key=lambda t: t.created or oldest, reverse=True)
            ready.sort(key=lambda t: t.state != "interrupted")
            for t in ready:
                free = [s for s in self.slots if s.sessionId is None]
                slot = t.lastSlot if t.lastSlot in free else (free[0] if free else None)
                if slot is None or self.active() >= self.limit():
                    waiting += 1
                    continue
                self.start(slot, t)
        self.threads = [th for th in self.threads if th.is_alive()]
        return len(matches), waiting

    def status(self, listed, waiting):
        with self.lock:
            busy = [s.sessionId[:8] for s in self.slots if s.sessionId]
            limit = self.limit()
        log(f"{listed} public match(es) listed, recording {len(busy)}/{len(self.slots)} {busy}"
            + (f", limited to {limit}" if limit < len(self.slots) else "")
            + (f", {waiting} waiting" if waiting else ""))

    def snapshot(self):
        """What every slot is doing right now (for the GUI)."""
        with self.lock:
            slots = []
            for s in self.slots:
                t = s.track or (self.tracks.get(s.sessionId) if s.sessionId else None)
                slots.append(dict(slot=s.index + 1, exe=s.exe, port=s.port, status=s.status, since=s.statusSince,
                                  sid=s.sessionId, map=t.mapName if t else "", frames=t.frames if t else 0,
                                  attempt=t.attempts if t else 0, framesTotal=s.framesTotal))
            return dict(slots=slots, limit=self.limit())

    # --- worker threads ---

    def run(self, slot, t):
        result = ("failed", "landed elsewhere", "never got into the match", time.time())
        try:
            slot.log(f"Assigned {t.sid} (attempt {t.attempts}/{MAX_ATTEMPTS})")
            r, landed, why = slot.join(t.sid)
            if r is None:
                result = ("failed", why, "never got into the match", time.time())
            else:
                t = self.on_landed(slot, t, landed)
                while t is not None:
                    result = record(slot, t, r)
                    if not (result[0] == "finished" and POST_MATCH_HOLD > 0 and not stopEvent.is_set()
                            and not str(result[2]).startswith("screen error") and result[2] != EARLY_CLOSE):
                        break  # (EARLY_CLOSE: the game is closed at once - keeping it open is what it is there to stop)
                    # The capture ran until the game itself left the match, so the end screens have been shown and
                    # recorded (2026-11-12 log: celebration room 43s, all captured) and the game is searching again.
                    # Keeping it is only useful when another match is running that it may join: if that is one another
                    # slot was recording and that slot's game gets dropped for it, this game carries the recording on.
                    with self.lock:
                        others = any(o is not t and o.state in ("new", "active", "interrupted")
                                     and not matchList.is_over(o.sid) for o in self.tracks.values())
                    if not others:
                        slot.log("Match over, end screens finished - closing the game")
                        break
                    nxt = post_match_hold(slot, t, lambda done=t: self.jumped_into(slot, done))
                    if not nxt:
                        break
                    with self.lock:
                        t.lastSlot = slot
                        self.finish(t, result[2])  # the finished match is saved now, not when the next one ends
                    t, r = nxt
                    result =("interrupted", "crashed", "script error", time.time())
        except Exception as e:
            log_error(f"{slot.tag} recording {t.sid if t else '?'}")
            result = ("interrupted", "crashed", f"script error: {e}", time.time())
        finally:
            for sid in [sid for sid, index in list(jumpedInto.items()) if index == slot.index]:
                jumpedInto.pop(sid, None)
            slot.set_status("closing")
            try:
                slot.kill()
            except Exception:
                log_error(f"{slot.tag} closing its game")
            self.release(slot, t, result)
            slot.set_status("idle")

    def on_landed(self, slot, t, landed):
        """The slot's game got into match `landed`. Returns the track to record, or None to give up."""
        with self.lock:
            if any(s.inMatch for s in self.slots if s is not slot):
                self.concurrentJoinOK = True  # two instances can be in matches at the same time
            if landed == t.sid:
                self.landedTarget += 1
                late = f", {int((datetime.now(timezone.utc) - t.created).total_seconds())}s after it was created" \
                    if t.created else ""
                slot.log(f"Joined {t.sid}{late}")
                slot.inMatch = True
                return t
            self.landedElsewhere += 1
            if not self.lobbyWarned and self.landedTarget == 0 and self.landedElsewhere >= 3:
                self.lobbyWarned = True
                log("WARNING: every launch so far landed in a different match than its -lobbyid; "
                    "instances will record whichever listed match they land in")
            t.state = "interrupted" if t.frames else "new"
            t.retryAt = time.time() + RETRY_DELAY
            other = self.tracks.get(landed)
            if other is not None and other.state in ("new", "interrupted") and not matchList.is_over(landed):
                other.state = "active"
                other.attempts += 1
                slot.sessionId = landed
                slot.inMatch = True
                slot.log(f"Landed in {landed} instead of {t.sid} - recording that match instead")
                return other
            why = "already being recorded" if self.busy(landed) else "not a public match we record"
            slot.log(f"Landed in {landed} instead of {t.sid} ({why}), giving up this attempt")
            return None

    def jumped_into(self, slot, done):
        """Called every second while the slot's game is kept open after its match `done` ended. That game queues again
        by itself; if it is now in a match we record, returns (track, response) to carry on recording that match with
        it, else None. A match another slot is still recording is only flagged (jumpedInto): that slot hands it over
        once its own game has been dropped (capture()), and the next call here picks it up."""
        state, r = slot.get_session()
        landed = session_id_of(r.content) if state == "match" else None
        if not landed or landed == done.sid:
            return None
        with self.lock:
            other = self.tracks.get(landed)
            if other is None or matchList.is_over(landed):
                return None
            if other.state == "active":
                holder = next((s for s in self.slots if s is not slot and s.sessionId == landed), None)
                if holder is not None and jumpedInto.get(landed) != slot.index:
                    jumpedInto[landed] = slot.index
                    slot.log(f"This game went on into {landed}, which {holder.tag} is recording - "
                             f"taking that recording over if that game gets dropped")
                return None
            if other.state not in ("new", "interrupted") or other.attempts >= MAX_ATTEMPTS:
                return None
            if other.state == "new" and (self.hold or self.active() > self.limit()):
                return None  # an update is waiting, or fewer views are wanted: don't start a new recording
            slot.log(f"This game went on into {landed} - "
                     + ("carrying on its recording here" if other.state == "interrupted" else "recording it"))
            other.state = "active"
            other.attempts += 1
            slot.sessionId = landed
            slot.inMatch = True
            jumpedInto.pop(landed, None)
            return other, r

    def release(self, slot, t, result):
        outcome, kind, detail, since = result
        with self.lock:
            slot.sessionId = None
            slot.inMatch = False
            slot.track = None
            if t is None:
                return
            # A failed join waits before the next try; a capture that broke mid-match relaunches soon
            t.retryAt = time.time() + (RETRY_DELAY if outcome == "failed" else RELAUNCH_DELAY)
            t.lastSlot = slot
            if outcome in ("finished", "stopped"):
                self.finish(t, detail)
                return
            t.state = "interrupted" if t.frames else "new"
            if not t.frames:
                shutil.rmtree(os.path.join(WORK_DIR, t.sid), ignore_errors=True)  # got in, but nothing captured
            if outcome == "failed" and kind == "hung at startup" and self.active():
                others = self.active()
                self.lower_limit(others, f"a new spectator view hung at start-up while {others} other(s) were "
                                         f"running - probably no GPU memory left (lower the game graphics to fit more)")
            if outcome == "failed":
                # A refused second login looks like a game that never gets in (or quits) while another
                # instance is in a match - and no two instances have ever been in matches together.
                inMatch = sum(1 for s in self.slots if s.inMatch)
                if kind in ("timeout", "died") and inMatch and not self.concurrentJoinOK:
                    self.concurrentJoinFails += 1
                    if self.concurrentJoinFails >= CONCURRENT_JOIN_FAILS:
                        self.concurrentJoinFails = 0
                        self.lower_limit(inMatch, "a second instance never gets into a match while "
                                                  "another one is running (one account, one game?)")
            else:
                slot.log(f"Lost {t.sid} ({kind}: {detail})")
                if kind == "dropped":
                    self.suspect_kick(slot, t, since)
            if t.attempts < MAX_ATTEMPTS:
                if t.state == "interrupted":
                    slot.log(f"Will relaunch into {t.sid} ({MAX_ATTEMPTS - t.attempts} attempt(s) left)")
            elif t.state == "interrupted":
                self.finish(t, f"gave up after {t.attempts} attempts")
            else:
                slot.log(f"Giving up on {t.sid} after {t.attempts} failed attempts")

    def suspect_kick(self, slot, t, since):
        """Instances sharing one account may log each other out. A drop-out that started while another
        instance was starting up (launched, still within its join time) counts as a suspected kick."""
        recent = [s.lastLaunch for s in self.slots
                  if s is not slot and 0 <= since - s.lastLaunch <= JOIN_TIMEOUT]
        if not recent:
            return
        self.kickSuspicions += 1
        log(f"{slot.tag} dropped out of {t.sid} while it was still running, {int(since - max(recent))}s after "
            f"another instance launched - instances may be kicking each other "
            f"({self.kickSuspicions}/{KICKS_BEFORE_LIMIT})")
        if self.kickSuspicions >= KICKS_BEFORE_LIMIT:
            self.kickSuspicions = 0
            self.lower_limit(self.maxActive - 1, "instances keep dropping out when another one launches")


# =============================================================================
# OBS / Twitch streaming (merged from combat_stream_service.py)
# =============================================================================

if os.name == "nt":
    from ctypes import wintypes
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = [_EnumWindowsProc, wintypes.LPARAM]
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.AdjustWindowRectEx.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD, wintypes.BOOL,
                                           wintypes.DWORD]
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, wintypes.UINT]
else:
    _user32 = None

# The game's window is as big as the desktop it starts on makes it (measured 2026-11-14: 1536x874 on a 1920x1080
# desktop, 1930x1054 on 2560x1440, once 2560x1440), and it draws at its window's size: OBS's game capture got
# exactly the window's size each time. On the 1920x1080 desktop OBS stretched 1536x874 by 1.25 to its 1080p canvas -
# the soft, blocky stream the owner saw. So the game on stream has its drawing area set to the canvas's size (and
# set again whenever it has changed, e.g. Windows shrinks windows when a remote desktop connects with a smaller
# screen). Settings key "stream_game_size": false leaves the window as the game made it.
STREAM_GAME_SIZE = True


def game_window_size(pid):
    """(hwnd, client width, client height) of a process's main game window, or None."""
    if _user32 is None:
        return None
    hwnd = _game_hwnd({pid})
    if not hwnd:
        return None
    rc = wintypes.RECT()
    if not _user32.GetClientRect(hwnd, ctypes.byref(rc)):
        return None
    return hwnd, rc.right - rc.left, rc.bottom - rc.top


def size_game_window(hwnd, width, height):
    """Resize a window so that its client area (what the game draws in) is width x height. The client area's
    top-left stays where it is; the frame may then reach past the screen, which Windows allows. True on success."""
    style = _user32.GetWindowLongW(hwnd, -16) & 0xFFFFFFFF    # GWL_STYLE
    exstyle = _user32.GetWindowLongW(hwnd, -20) & 0xFFFFFFFF  # GWL_EXSTYLE
    frame = wintypes.RECT(0, 0, width, height)
    if not _user32.AdjustWindowRectEx(ctypes.byref(frame), style, False, exstyle):
        return False
    now = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(now))
    # SWP_NOZORDER | SWP_NOACTIVATE: never bring the game in front of the owner's windows or take the focus
    return bool(_user32.SetWindowPos(hwnd, None, now.left, now.top, frame.right - frame.left,
                                     frame.bottom - frame.top, 0x0004 | 0x0010))


def _obs_escape(text):
    # OBS stores the window as "title:class:exe" and escapes ':' and '#' inside each part
    return text.replace("#", "#22").replace(":", "#3A")


def obs_window_for(pid, exe):
    """OBS 'window' setting ("title:class:exe") for the main visible titled window of a process, or None."""
    if _user32 is None:
        return None
    found = []

    def callback(hwnd, _):
        owner = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and _user32.IsWindowVisible(hwnd):
            title, cls = ctypes.create_unicode_buffer(512), ctypes.create_unicode_buffer(256)
            _user32.GetWindowTextW(hwnd, title, 512)
            _user32.GetClassNameW(hwnd, cls, 256)
            if title.value:
                found.append((title.value, cls.value))
                return False
        return True

    _user32.EnumWindows(_EnumWindowsProc(callback), 0)
    if not found:
        return None
    title, cls = found[0]
    return f"{_obs_escape(title)}:{_obs_escape(cls)}:{_obs_escape(exe)}"


class ObsStreamer:
    """Streams whichever spectator view is in a match. Runs in its own thread with its own event loop."""

    def __init__(self, dispatcher):
        self.dispatcher = dispatcher
        self.ws = None
        self.lastError = None
        self.weStarted = False
        self.canvas = None       # (width, height) of OBS's canvas, read once per connection
        self.sizeTries = {}      # pid -> resizes asked for that did not hold

    async def _call(self, request_type, data=None):
        if self.ws is None or not self.ws.is_identified():
            ws = simpleobsws.WebSocketClient(url=f"ws://localhost:{OBS_PORT}", password=OBS_PASSWORD)
            await ws.connect()
            if not await ws.wait_until_identified():
                await ws.disconnect()
                raise ConnectionError("could not identify with obs-websocket (wrong password?)")
            self.ws = ws
            log("OBS: connected")
        resp = await self.ws.call(simpleobsws.Request(request_type, data))
        if not resp.ok():
            raise RuntimeError(f"OBS {request_type} failed: {resp.requestStatus.comment}")
        return resp

    async def _drop(self):
        if self.ws is not None:
            try:
                await self.ws.disconnect()
            except Exception:
                pass
        self.ws = None
        self.canvas = None  # the canvas may be changed in OBS while we are away

    def in_match_games(self):
        """(slot, pid) of every spectator view whose game is in a match right now."""
        with self.dispatcher.lock:
            slots = [s for s in self.dispatcher.slots if s.inMatch]
        games = []
        for slot in slots:
            for proc in slot.processes():
                games.append((slot, proc.pid))
                break
        return games

    def joining(self):
        """True while some spectator view has been given a match but is not in it yet (launching / loading)."""
        with self.dispatcher.lock:
            return any(s.sessionId is not None and not s.inMatch for s in self.dispatcher.slots)

    async def _fill_canvas(self):
        """Make the game source fill OBS's canvas whatever size the game window is (the window size follows the
        display: remote desktop, the virtual monitor...). A fixed scale would shrink or overflow when it changes."""
        video = (await self._call("GetVideoSettings")).responseData
        scene = (await self._call("GetCurrentProgramScene")).responseData["currentProgramSceneName"]
        item = (await self._call("GetSceneItemId", {"sceneName": scene, "sourceName": OBS_CAPTURE_SOURCE})).responseData["sceneItemId"]
        want = {"positionX": 0, "positionY": 0, "alignment": 5, "rotation": 0,
                "boundsType": "OBS_BOUNDS_SCALE_OUTER", "boundsAlignment": 0,
                "boundsWidth": video["baseWidth"], "boundsHeight": video["baseHeight"],
                "cropLeft": 0, "cropTop": 0, "cropRight": 0, "cropBottom": 0}
        have = (await self._call("GetSceneItemTransform", {"sceneName": scene, "sceneItemId": item})).responseData["sceneItemTransform"]
        if any(have.get(k) != v for k, v in want.items()):
            await self._call("SetSceneItemTransform", {"sceneName": scene, "sceneItemId": item, "sceneItemTransform": want})
            log(f"OBS: '{OBS_CAPTURE_SOURCE}' set to fill the {video['baseWidth']}x{video['baseHeight']} canvas")

    async def _size_game(self, slot, pid):
        """Give the game on stream a drawing area of exactly OBS's canvas size (see STREAM_GAME_SIZE), so OBS
        neither stretches nor shrinks its picture. Cheap when nothing has to change; called every poll."""
        if not STREAM_GAME_SIZE or self.sizeTries.get(pid, 0) >= 3:
            return
        if self.canvas is None:
            video = (await self._call("GetVideoSettings")).responseData
            self.canvas = (int(video["baseWidth"]), int(video["baseHeight"]))
        found = await asyncio.to_thread(game_window_size, pid)
        if found is None:
            return
        hwnd, w, h = found
        if (w, h) == self.canvas:
            return
        tries = self.sizeTries.get(pid, 0) + 1
        self.sizeTries[pid] = tries
        ok = await asyncio.to_thread(size_game_window, hwnd, *self.canvas)
        after = await asyncio.to_thread(game_window_size, pid)
        got = (after[1], after[2]) if after else (w, h)
        note = "" if ok else " (Windows refused)"
        if got != self.canvas and got != (w, h):
            # Windows keeps a framed window within the screen (live 2026-11-14 on a 1920x1080 desktop: 1920x1061
            # at most). The game draws at whatever it gets, so take it: OBS then stretches by ~2 %, not 25 %.
            note = f" - Windows allows {got[0]}x{got[1]} on this screen, kept"
            self.sizeTries[pid] = 3
        log(f"OBS: {slot.exe} drew at {w}x{h} - window set to draw at {self.canvas[0]}x{self.canvas[1]}{note}")
        if tries >= 3 and got == (w, h):
            log(f"OBS: {slot.exe} keeps changing its size back - left as it is")

    async def _capture(self, slot, pid):
        window = await asyncio.to_thread(obs_window_for, pid, slot.exe)
        if window is None:
            return False
        try:
            await self._size_game(slot, pid)
        except Exception as e:  # cosmetic: never let it stop the stream
            log(f"OBS: could not size {slot.exe}'s window ({e})")
        # priority 2 = match executable: every Echo VR window has the same title, the exe name is unique
        await self._call("SetInputSettings", {
            "inputName": OBS_CAPTURE_SOURCE,
            "inputSettings": {"window": window, "capture_mode": "window", "priority": 2, "capture_audio": True},
        })
        log(f"OBS: source '{OBS_CAPTURE_SOURCE}' now capturing {slot.exe} (pid {pid})")
        try:
            await self._fill_canvas()
        except Exception as e:  # layout is cosmetic: never let it stop the stream
            log(f"OBS: could not size '{OBS_CAPTURE_SOURCE}' to the canvas ({e})")
        if MUTE_DESKTOP_AUDIO:
            inputs = (await self._call("GetInputList", {"inputKind": "wasapi_output_capture"})).responseData["inputs"]
            for inp in inputs:
                name = inp["inputName"]
                if not (await self._call("GetInputMute", {"inputName": name})).responseData["inputMuted"]:
                    await self._call("SetInputMute", {"inputName": name, "inputMuted": True})
                    log(f"OBS: muted desktop audio source '{name}'")
        return True

    async def run(self):
        lastInMatch = time.monotonic()
        capturedPid = None
        startFailures = 0  # stream starts in a row that did not leave OBS streaming
        nextStart = 0.0    # time.monotonic() before which no new start is asked for
        fullerPolls = 0    # checks in a row in which another view's match was much fuller than the one on stream
        lastSwitch = 0.0
        while not stopEvent.is_set():
            await asyncio.sleep(OBS_POLL)
            try:
                games = await asyncio.to_thread(self.in_match_games)
                if games:
                    lastInMatch = time.monotonic()
                    # Which view is streamed: the one already on stream while its match runs; when that ends, the
                    # fullest match. A running match is only left for one that has stayed OBS_SWITCH_PLAYERS fuller
                    # for OBS_SWITCH_POLLS checks, and not more often than every OBS_SWITCH_EVERY seconds.
                    fullest = max(games, key=lambda g: g[0].matchPlayers)
                    shown = next((g for g in games if g[1] == capturedPid), None)
                    want = None
                    if shown is None:
                        want = fullest
                    elif (fullest[1] != capturedPid
                          and fullest[0].matchPlayers >= shown[0].matchPlayers + OBS_SWITCH_PLAYERS):
                        fullerPolls += 1
                        if fullerPolls >= OBS_SWITCH_POLLS and time.monotonic() - lastSwitch >= OBS_SWITCH_EVERY:
                            want = fullest
                            log(f"OBS: {fullest[0].exe}'s match has {fullest[0].matchPlayers} players, the one on "
                                f"stream {shown[0].matchPlayers} - switching to it")
                    else:
                        fullerPolls = 0
                    if want is not None and await self._capture(*want):
                        capturedPid, lastSwitch, fullerPolls = want[1], time.monotonic(), 0
                    elif shown is not None:
                        try:
                            await self._size_game(*shown)
                        except Exception as e:  # cosmetic: never let it disturb the stream
                            log(f"OBS: could not size {shown[0].exe}'s window ({e})")
                idle = time.monotonic() - lastInMatch
                # another view on its way into a match: don't drop the stream just before it gets there
                hold = not games and idle < OBS_JOIN_HOLD and await asyncio.to_thread(self.joining)
                streaming =(await self._call("GetStreamStatus")).responseData["outputActive"]
                if streaming:
                    startFailures = 0
                if games and not streaming and time.monotonic() >= nextStart:
                    # A stream that will not start makes OBS open an error box per request; asked every few seconds
                    # those stacked until OBS crashed, so failed starts are spaced out: 30 s, 60 s, 120 s, then 30 min.
                    wait = (30, 60, 120)[startFailures] if startFailures < 3 else 1800
                    nextStart = time.monotonic() + wait  # also covers a start request that raises
                    startFailures += 1
                    if TWITCH_STREAM_KEY:
                        await self._call("SetStreamServiceSettings", {
                            "streamServiceType": "rtmp_common",
                            "streamServiceSettings": {"service": "Twitch", "server": TWITCH_SERVER,
                                                      "key": TWITCH_STREAM_KEY}})
                    log("OBS: starting stream")
                    await self._call("StartStream")
                    await asyncio.sleep(8)  # give OBS time to connect, or to fail
                    if (await self._call("GetStreamStatus")).responseData["outputActive"]:
                        self.weStarted = True
                        startFailures, nextStart = 0, 0.0
                    else:
                        log(f"OBS: did not start streaming (failed start {startFailures} in a row; see the OBS log) - "
                            f"trying again in {wait}s")
                elif not games and not hold and streaming and idle >= OBS_STOP_DELAY:
                    log(f"OBS: no match for {idle:.0f}s - stopping stream")
                    await self._call("StopStream")
                    self.weStarted = False
                    capturedPid = None
                self.lastError = None
            except Exception as e:
                msg = repr(e)
                if msg != self.lastError:  # OBS not running is normal: say it once, not every poll
                    log(f"OBS: {msg} (will keep retrying)")
                    self.lastError = msg
                await self._drop()
                capturedPid = None
        if self.weStarted and self.ws is not None:  # script is stopping: don't leave a stream with no capture
            try:
                await self._call("StopStream")
                log("OBS: stream stopped")
            except Exception:
                pass
        await self._drop()


def start_obs_streamer(dispatcher):
    """Start the streaming thread if enabled and possible. Returns the thread or None."""
    if not OBS_ENABLED:
        return None
    if simpleobsws is None:
        log("OBS streaming skipped: 'simpleobsws' is not installed (pip install simpleobsws) - recording is unaffected")
        return None
    if not TWITCH_STREAM_KEY:
        log("OBS: TWITCH_STREAM_KEY not set - streaming to whatever service OBS is already set up for")
    th = threading.Thread(target=lambda: asyncio.run(ObsStreamer(dispatcher).run()), daemon=True, name="obs")
    th.start()
    return th


# --- combat_stream_service.py, run inside this program ------------------------------------------------------------
# The GUI runs it on a background thread from opening to closing (settings key "stream_service", on by default), so the
# PC needs no Python. It decides for itself what to do: it stands by while "Stream to OBS" is ticked.
STREAM_SERVICE_FILE = "combat_stream_service.py"
BUNDLED_STREAM_SERVICE = None  # the file's text, filled in by the single-file bundle (build_bundle.py)
_streamService = None          # (module, event loop, thread) once running


def _load_stream_service():
    source = BUNDLED_STREAM_SERVICE
    if source is None:  # running from source: <data root folder>\combat_stream_service.py, two levels above app\
        with open(os.path.join(SCRIPT_DIR, os.pardir, os.pardir, STREAM_SERVICE_FILE), "rb") as f:
            source = f.read()
    module = type(sys)("combat_stream_service")
    module.__file__ = os.path.join(SCRIPT_DIR, STREAM_SERVICE_FILE)  # it looks for the settings file next to itself
    exec(compile(source.decode("utf-8"), module.__file__, "exec"), module.__dict__)
    return module


def _separate_stream_service():
    """Process id of a copy of the service started by hand, or None."""
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if ("python" in (proc.info["name"] or "").lower() and proc.info["pid"] != os.getpid()
                    and any(STREAM_SERVICE_FILE in arg for arg in proc.info["cmdline"] or [])):
                return proc.info["pid"]
        except (psutil.Error, TypeError):
            pass
    return None


def start_stream_service():
    """Start the background stream service, once. A problem here must never affect recording."""
    global _streamService
    if _streamService is not None:
        return
    if simpleobsws is None:
        log("OBS service not started: 'simpleobsws' is not available - recording is unaffected")
        return
    try:
        module = _load_stream_service()
        module.EMBEDDED = True
        module.print = lambda *args: log("OBS service: " + " ".join(str(a) for a in args))  # a windowed .exe has no console
        other = _separate_stream_service()
        if other:
            log(f"WARNING: a separate combat_stream_service.py is running (process {other}). "
                "Close it: a copy started before this version would fight this program over OBS")
        loop = asyncio.new_event_loop()

        def run():
            try:
                loop.run_until_complete(module.echo_obs_start())
            except Exception:
                log_error("the OBS stream service (recording is unaffected)")

        thread = threading.Thread(target=run, daemon=True, name="obs-service")
        thread.start()
        _streamService = (module, loop, thread)
        log("OBS service: running in the background")
    except Exception:
        log_error("starting the OBS stream service (recording is unaffected)")


def stop_stream_service():
    """The program is closing: stop the stream if the service started it."""
    if _streamService is None:
        return
    module, loop, thread = _streamService
    if not thread.is_alive():
        return
    try:
        asyncio.run_coroutine_threadsafe(module.stop_started_stream(), loop).result(timeout=10)
    except Exception as e:
        log(f"OBS service: could not stop the stream on exit: {e!r}")


# =============================================================================
# Game window helpers + post-match hold
# =============================================================================

def _game_hwnd(pids):
    """The main visible titled window of any of these processes, or None."""
    found = []

    def callback(hwnd, _):
        owner = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value in pids and _user32.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(256)
            _user32.GetWindowTextW(hwnd, title, 256)
            if title.value:
                found.append(hwnd)
                return False
        return True

    _user32.EnumWindows(_EnumWindowsProc(callback), 0)
    return found[0] if found else None


def screen_text(hwnd):
    """{"ok","black","w","h","text"} for what a window shows (screen_text.ps1), or None if it couldn't be read."""
    if not os.path.isfile(SCREEN_SCRIPT):
        return None
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", SCREEN_SCRIPT,
                              "-Hwnd", str(int(hwnd))], capture_output=True, timeout=30,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        # raw bytes, decoded leniently: OCR often reads junk characters (the decorative arc on the error screens),
        # and a strict decode used to throw the whole read away - so that screen was never checked
        text = (out.stdout or b"").decode("utf-8", "replace")
        return json.loads(text) if text.strip() else None
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return None


def post_match_hold(slot, t, check=None):
    """The match is over, its end screens are done and the game is searching for a match again: keep it open for
    POST_MATCH_HOLD seconds (less if the game closes by itself or shows an error screen) in case it joins a match we
    record. `check` is called every second; the first thing it returns that isn't None ends the wait and is returned
    (Dispatcher.jumped_into)."""
    slot.set_status("finding next match")
    slot.log(f"Match over, end screens finished - the game is searching again; keeping it up to {POST_MATCH_HOLD}s "
             f"in case it joins another match we record")
    start = time.time()
    while not stopEvent.is_set():
        # a little longer while this game is waiting to take over another slot's recording
        pending = check is not None and slot.index in list(jumpedInto.values())
        if time.time() - start >= POST_MATCH_HOLD + (TAKEOVER_WAIT if pending else 0):
            break
        if not slot.processes():
            slot.log("Game closed by itself")
            return None
        hit = slot.screen_error()
        if hit:
            slot.log(f'Screen shows "{hit}" - closing the game now')
            return None
        if check is not None:
            try:
                got = check()
            except Exception:
                log_error(f"{slot.tag} checking where its game went after the match")
                check = got = None
            if got is not None:
                return got
        time.sleep(1)
    return None


def setup():
    """Close leftovers, prepare the exe copies and ports. Returns a ready Dispatcher, or None."""
    if not claim_single_instance():
        log("ERROR: APICapture is already running for this game folder - close the other copy first. "
            "Two copies would put this account into the same match twice, which crashes the game.")
        return None
    try:
        with open(LAUNCHER_SETTINGS, encoding="utf-8-sig") as f:
            learn_own_name((json.load(f).get("relay_account") or {}).get("name"))
    except (OSError, ValueError, TypeError, AttributeError):
        pass  # no launcher settings: the name is learned from the first game that joins instead
    with _portLock:
        _claimedPorts.clear()
    # Leftovers from a previous run (which may have had more views): close every slot exe that's running
    allSlots = [Slot(i, SLOT_EXE_NAME.format(i + 1)) for i in range(max(MAX_INSTANCES, MAX_VIEWS))]
    leftovers = [slot for slot in allSlots if slot.processes()]
    for slot in leftovers:
        slot.kill()  # also unlocks their exe files and ports
    slots = allSlots[:MAX_INSTANCES]
    if leftovers:
        # Those games may still have been in matches: let the server drop them before launching into any
        log(f"Closed {len(leftovers)} game(s) left running by a previous run - waiting {RELAUNCH_DELAY}s")
        stopEvent.wait(RELAUNCH_DELAY)
    slots = [slot for slot in slots if ensure_exe(slot.exe)]
    if not slots:
        log(f"ERROR: no usable game exes in {GAME_DIR} - check GAME_DIR / SOURCE_EXE")
        return None
    for slot in slots:
        slot.port = claim_port()
    log(f"APICapture started: {len(slots)} instance(s) on ports {[s.port for s in slots]}, "
        f"saving replays to {replay_root()}")
    dispatcher = Dispatcher(slots)
    if saves_running():
        log(f"{saves_running()} save(s) from the previous run still in progress - waiting before looking for leftovers")
        wait_for_saves()
    dispatcher.load_leftovers()
    return dispatcher


def run_capture(dispatcher):
    """Record until stopEvent is set (GUI Stop button / Ctrl+C), then shut down cleanly."""
    lastStatus = 0
    obsThread = start_obs_streamer(dispatcher)
    try:
        while not stopEvent.is_set():
            try:
                listed, waiting = dispatcher.tick()
                if time.time() - lastStatus >= STATUS_EVERY:
                    dispatcher.status(listed, waiting)
                    lastStatus = time.time()
            except requests.exceptions.RequestException as e:
                log(f"Match list unavailable: {e}")
            except Exception:
                # Errors here are ours, not the games' - keep the running captures going
                log_error("in the main loop")
            end = time.time() + MATCHES_POLL
            while time.time() < end and not stopEvent.is_set():
                time.sleep(0.25)
    finally:
        shutdown(dispatcher)
        if obsThread is not None:
            obsThread.join(timeout=10)


def shutdown(dispatcher):
    log("Stopping - saving captures")
    stopEvent.set()
    for th in list(dispatcher.threads):
        th.join(timeout=60)
    with dispatcher.lock:
        for t in dispatcher.tracks.values():
            if t.state == "interrupted":
                dispatcher.finish(t, "script stopped")
    for slot in dispatcher.slots:
        slot.kill()
        slot.set_status("idle")
    # Only report "Stopped" once every capture is saved: a Start pressed before that used to find a raw capture that the
    # save thread was still about to remove, and resumed it - into a folder that then vanished under it.
    wait_for_saves()
    log("Stopped")


def main():
    load_settings()
    dispatcher = setup()
    if dispatcher is None:
        return
    try:
        run_capture(dispatcher)
    except KeyboardInterrupt:
        pass  # run_capture() has already shut down and saved everything


if __name__ == "__main__":
    main()
