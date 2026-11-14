"""Spectator camera for Echo Combat: directs the camera of an Echo VR spectator game through the game's own API.

    python spectator_camera.py                   the game on this PC, API on port 6721 (the game's default)
    python spectator_camera.py --port 6722       the game was started with -httpport 6722
    python spectator_camera.py --replay FILE     no game: runs over a saved .echoreplay and lists what it would show

The game must be a spectator (echovr.exe -spectatorstream) with API access switched on ("EnableAPIAccess": true in
settings_mp_v2.json, or the in-game setting). Python 3.9 or newer; nothing else to install, and no other files: it
needs only camera_director.py, map_geometry.py and map_free.py beside it (the map data is inside those). No game at
hand: python camera_test.py checks the camera code, python live_test.py runs this program against a stand-in for a
game (that one plays a saved replay as the game).

What it does, in an Echo Combat match:
  * during play it follows the action: a camera behind the player worth watching, in space players have been in
    (map_free.py), with as much of the fighting around that player in the picture as it can get - or on the path
    the player has just flown where no such place is known - standing still while the player is near, following
    when it gets away; or one of the game's own fixed cameras when many players are fighting in one place
    (camera_director.py)
  * before a match and between rounds, when everybody is in the war rooms, a steady camera of its own there,
    holding one room's players, then the other's
  * when the match is over it shows the players in the celebration room and then the scoreboard, close enough to
    read

Each part can be switched off (see --help), also while it runs: put {"camera": "game"} into
spectator_camera.settings.json next to this file and it lets go within 5 seconds.

GENERATED FILE. This is the camera code of the ECRanked recorder (APICapture.py) with a small program around it;
it is written by export_camera_project.py there. Change the camera in the recorder, not here.
"""
import argparse
import http.client
import json
import math
import os
import re
import select
import sys
import threading
import time
import traceback
import zipfile
from datetime import datetime

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)
FRAMERATE = 30   # /session frames read a second
SETTINGS_FILE = os.path.join(SCRIPT_DIR, "spectator_camera.settings.json")  # optional, see camera_setting()
stopEvent = threading.Event()


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def log_error(context):
    """Call inside an except block: says where it happened and prints the traceback."""
    log(f"ERROR in {context}:\n{traceback.format_exc().rstrip()}")


try:
    import camera_director  # what to show during play; imports map_geometry (walls, the game's fixed cameras) and
    #                         map_free (where players have been: places for the camera, the war rooms)
except Exception:  # without it the celebration room shots and the war rooms still work
    log_error("loading camera_director.py - following the action is off")
    camera_director = None


def replay_root():
    """Where saved replays are looked for by camera_test.py and camera_sim.py: <data>/Replays/<map>/*.echoreplay,
    <data> being the ECRANKED_DIR environment variable or the folder "data" next to this file."""
    import ecranked_paths
    return ecranked_paths.subdir("Replays")


