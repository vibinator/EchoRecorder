

# =============================================================================
# The program around it: one spectator game, nothing recorded
# =============================================================================

class Game:
    """One spectator game whose camera is directed: what the camera code keeps about it (in the recorder these are
    fields of a recording slot)."""
    index = 0

    def __init__(self, port):
        self.port = port
        self.tag = f"[game:{port}]"
        self.cam = None               # CameraLink: the thread that sends this game its camera
        self.camTaken = False         # the game has taken a camera request: its camera is ours from then on
        self.uiHidden = False         # the game's overlay is switched off (celebration room)
        self.new_match()

    def new_match(self):
        """Start afresh for another match. The sender and what it knows of the game's camera are kept: the game is
        the same."""
        self.camOff = self.camSeen = False
        self.camOffSince = None
        self.camAskAt = 0.0
        self.director = None
        self.roomSince = self.roomGone = self.waitSince = self.noPoseSince = None
        self.roomLeftAt = self.warLogAt = self.followAt = self.uiAskAt = self.followSince = 0.0
        self.followNum, self.followAstray = -1, 0
        self.followPlay = False
        self.matchPlayers = 0

    def log(self, msg):
        log(f"{self.tag} {msg}")


class Track:
    """The match being watched: how many frames of it have been read (the celebration room is only looked for
    after ROOM_MIN_PLAY seconds of them: a match's waiting area must not be taken for it)."""
    frames = 0


SESSION_ID = re.compile(rb'"sessionid"\s*:\s*"([^"]*)"')


def run_live(port):
    """Read the game's /session 30 times a second and direct its camera until Ctrl+C."""
    game, track = Game(port), Track()
    conn = None
    session = None
    waiting = None
    nextFrame = time.time()
    said = 0.0
    log(f"Spectator camera for the game on port {port} - Ctrl+C to stop. Camera: {CAMERA}"
        + ("" if CAMERA == "game" else f" (celebration room {'on' if CAMERA_ROOM else 'off'}"
           + (f", behind the player {'on' if CAMERA_BEHIND else 'off'}, fixed cameras {'on' if CAMERA_FIXED else 'off'}, "
              f"war rooms {'off' if not CAMERA_WAR_ROOMS else 'its own camera' if CAMERA_WAR_OWN else 'the follow view'})"
              if CAMERA == "director" else ")")))
    try:
        while not stopEvent.is_set():
            now = time.time()
            body = None
            try:
                if conn is None:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                conn.request("GET", "/session")
                reply = conn.getresponse()
                data = reply.read()
                if reply.status == 200:
                    body = data
            except (OSError, http.client.HTTPException):
                if conn is not None:
                    conn.close()
                conn = None
            found = SESSION_ID.search(body) if body else None
            if found is None:
                # no game, or the game is not in a match (the lobby answers /session with an error)
                if waiting is None or now - said > 60:
                    said = now
                    log("Waiting for the game to be in a match" if waiting is None else "... still waiting for a match")
                waiting = waiting or now
                if game.cam is not None:
                    game.cam.release()
                time.sleep(1.0)
                nextFrame = time.time()
                continue
            if waiting is not None or found.group(1) != session:
                waiting, session = None, found.group(1)
                track.frames = 0
                game.new_match()
                log(f"In match {session.decode(errors='replace')[:8]}")
            track.frames += 1
            camera_setting(now)
            if (CAMERA != "game" or game.camTaken) and not game.camOff:
                try:
                    room_camera_tick(game, track, body, now)
                except Exception:  # (the recorder does the same: a camera fault must never cost it a recording)
                    game.camOff = True
                    log_error("the camera - left alone for the rest of this match")
                    if game.cam is not None and game.camTaken:
                        game.cam.release()
                        game.cam.ask("/camera_mode", {"mode": "follow", "num": 0})
            if track.frames % (FRAMERATE * 60) == 0 and game.director:
                c = game.director.counts
                game.log(f"so far: {c['subjects']} trail views, {c['static']} fixed-camera views, {c['cameras']} cuts")
            nextFrame += 1 / FRAMERATE
            delay = nextFrame - time.time()
            if delay > 0:
                time.sleep(delay)
            elif delay < -1:
                nextFrame = time.time()  # fell far behind (the game stalled): no burst to catch up
    except KeyboardInterrupt:
        pass
    finally:
        # The game never takes its camera back by itself: leave it in the game's own follow view, not standing still.
        link = game.cam
        if link is not None and game.camTaken:
            log("Stopping - leaving the game in its own follow view")
            link.release()
            link.ask("/camera_mode", {"mode": "follow", "num": 0})
            if game.uiHidden:
                link.ask("/ui_visibility", {"enabled": True})
            deadline = time.time() + 2.0
            while (link.requests or link.asked is not None) and time.time() < deadline:
                time.sleep(0.05)
        stopEvent.set()
        if link is not None and link.thread is not None:
            link.thread.join(1.0)  # (it closes its connections to the game; left to the end of the program they are dropped)
        if conn is not None:
            conn.close()


def run_replay(path):
    """No game: run the director over a saved replay and list what it would show."""
    if camera_director is None:
        log("camera_director.py could not be loaded")
        return
    with zipfile.ZipFile(path) as z:
        lines = z.read([n for n in z.namelist() if n.endswith(".echoreplay")][0]).split(b"\n")
    director = camera_director.Director()
    director.fixed, director.behind = CAMERA_FIXED, CAMERA_BEHIND
    names, t0, shown, since, playing = {}, None, None, None, False
    for line in lines:
        if b"\t" not in line:
            continue
        stamp, body = line.split(b"\t", 1)
        try:
            frame = json.loads(body)
            now = datetime.strptime(stamp.decode()[:26], "%Y-%m-%d %H:%M:%S.%f").timestamp()
        except ValueError:
            continue
        t0 = t0 or now
        place, _ = players_place(frame)
        for p in camera_director.players_of(frame):
            names[p.uid] = p.name
        if place != "play":
            if playing:
                director.lost()
                print(f"  {now - t0:7.1f}s  players {'in the celebration room' if place == 'room' else 'in the war rooms'}")
            playing, shown = False, None
            continue
        playing = True
        director.tick(frame, now)
        view = director.view
        if view != shown:
            shown, since = view, now
            if view is None:
                what = "nothing to show yet (the game's follow view)"
            elif view[0] == "trail":
                what = f"trail view of {names.get(view[1], view[1])}"
            else:
                what = f"fixed camera {view[1]} at {tuple(round(x, 1) for x in director.statics[view[1]][:3])}"
            print(f"  {now - t0:7.1f}s  {what}")
    c = director.counts
    print(f"{c['subjects']} views of a player ({c['turned']} had by turning, without a cut), {c['static']} fixed-camera views "
          f"({c['crowd']} for a crowd), {c['cameras']} cuts" + (f"; behind its player {100 * c['behind'] / c['on a player']:.0f}% of "
                                                                  f"the time on a player" if c.get("on a player") else ""))


def main():
    global CAMERA, CAMERA_ROOM, CAMERA_FIXED, CAMERA_WAR_ROOMS, CAMERA_WAR_OWN, CAMERA_BEHIND
    parser = argparse.ArgumentParser(description="Directs the camera of an Echo VR spectator game in Echo Combat matches.")
    parser.add_argument("--port", type=int, default=6721, help="the game's API port (-httpport; default 6721)")
    parser.add_argument("--camera", choices=("director", "room", "game"), default=None,
                        help="director: all of it (default). room: only the celebration room shots. game: nothing")
    parser.add_argument("--no-room", action="store_true", help="no celebration room shots")
    parser.add_argument("--no-behind", action="store_true",
                        help="keep the camera on the player's own path instead of behind the player")
    parser.add_argument("--no-fixed", action="store_true", help="never use the game's fixed cameras")
    parser.add_argument("--no-war-rooms", action="store_true", help="stay in the map while everybody is in the war rooms")
    parser.add_argument("--no-war-own", action="store_true",
                        help="in the war rooms the game's follow view of one player, not a steady camera of its own")
    parser.add_argument("--replay", metavar="FILE", help="no game: run over a saved .echoreplay and list the views")
    args = parser.parse_args()
    try:  # the settings file, if there is one (the same keys as the recorder's)
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            settings = json.load(f)
        if settings.get("camera") in ("director", "room", "game"):
            CAMERA = settings["camera"]
        for key, name in CAMERA_PARTS:
            if isinstance(settings.get(key), bool):
                globals()[name] = settings[key]
        # (what the command line says below stands until that file is changed: it is read again every 5 s)
        _cameraSetting[1] = os.path.getmtime(SETTINGS_FILE)
    except (OSError, ValueError, AttributeError):
        pass
    if args.camera:
        CAMERA = args.camera
    CAMERA_ROOM, CAMERA_FIXED = CAMERA_ROOM and not args.no_room, CAMERA_FIXED and not args.no_fixed
    CAMERA_WAR_ROOMS = CAMERA_WAR_ROOMS and not args.no_war_rooms
    CAMERA_WAR_OWN, CAMERA_BEHIND = CAMERA_WAR_OWN and not args.no_war_own, CAMERA_BEHIND and not args.no_behind
    if args.replay:
        run_replay(args.replay)
    else:
        run_live(args.port)


if __name__ == "__main__":
    main()
