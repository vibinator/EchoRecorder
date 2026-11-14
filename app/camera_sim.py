"""Runs the camera director over saved replays, frame by frame as the recorder does, and compares what its camera
would have shown with what the game's own camera showed (the camera position recorded in each frame).

    python camera_sim.py                 (the 2 fullest matches per map recorded before the recorder moved the camera)
    python camera_sim.py 1               (1 per map)
    python camera_sim.py --newest 2      (the 2 newest per map from before that, whatever their size)
    python camera_sim.py <replay> ...    (these replays)

The director's camera is exact here: its pose goes through CameraLink.work_out(), so what is measured is what would
be sent to the game, after the per-frame smoothing. Whether a wall is in the way is the map model's guess for both
cameras, and the game's camera is judged more generously (anybody within 50 degrees of its middle counts as in the
picture). Nothing is sent anywhere; no game is needed.

What the lines mean:
  kills        a kill counts as shown when the killer or the victim was in the picture in the 1.5 s before it
  body         seconds the director's own player was a body already (told by the player leaving the map 6.7 s later)
  stands       share of the time the camera does not move (under 0.2 m/s); speed and turning are of the camera as sent
  jolt         the 99th percentile of the change of the camera's speed from one frame to the next, in m/s
"""
import glob
import json
import math
import os
import sys
import time
import zipfile
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ecranked_paths  # noqa: E402
import camera_director as D  # noqa: E402
try:
    import APICapture as A  # noqa: E402  (in the recorder)
except ImportError:
    import spectator_camera as A  # noqa: E402  (in the standalone project: the same camera code)

ASPECT = 16 / 9
OWN_CAMERA_FROM = datetime(2026, 11, 12, 2, 0).timestamp()  # replays recorded after this had the recorder's camera
MAPS = {"dyson": "mpl_combat_dyson", "combustion": "mpl_combat_combustion", "fission": "mpl_combat_fission",
        "surge": "mpl_combat_gauss"}


class SimSlot:
    tag = "[sim]"
    index = 0
    port = 1
    camTaken = False
    uiHidden = False

    def log(self, m):
        pass


def forward_of(p):
    return (2 * (p["qx"] * p["qz"] + p["qw"] * p["qy"]), 2 * (p["qy"] * p["qz"] - p["qw"] * p["qx"]),
            1 - 2 * (p["qx"] ** 2 + p["qy"] ** 2))


def in_frame(cam, fwd, fovy, p, walls, margin=0.9):
    """player p is inside the picture of a level camera (no roll) and not behind a wall"""
    to = D._sub(p.pos, cam)
    d = D._len(to)
    if not 0.3 < d < 45:
        return False
    fl = math.hypot(fwd[0], fwd[2]) or 1e-6
    right = (fwd[2] / fl, 0.0, -fwd[0] / fl)
    up = (-fwd[1] * fwd[0] / fl, fl, -fwd[1] * fwd[2] / fl)
    z = to[0] * fwd[0] + to[1] * fwd[1] + to[2] * fwd[2]
    if z <= 0:
        return False
    x = abs(to[0] * right[0] + to[2] * right[2]) / z
    y = abs(to[0] * up[0] + to[1] * up[1] + to[2] * up[2]) / z
    t = math.tan(fovy / 2)
    return y < t * margin and x < t * ASPECT * margin and walls.clear(cam, p.pos)


def in_cone(cam, fwd, p, walls):
    to = D._sub(p.pos, cam)
    d = D._len(to)
    return 0.3 < d < 45 and D._cos(fwd, to) > math.cos(math.radians(50)) and walls.clear(cam, p.pos)


def q(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(len(v) * p))] if v else float("nan")


def lines_of(path):
    with zipfile.ZipFile(path) as z:
        return z.read([n for n in z.namelist() if n.endswith(".echoreplay")][0]).split(b"\n")


def run(path, verbose=True):
    director = D.Director()
    link = A.CameraLink(SimSlot())
    link.mode = "api"
    link.frame = 1 / 32
    stats = {k: dict(kills=0, seen=0, both=0, ticks=0, none=0, inview=0) for k in ("game", "director")}
    recent = {"game": [], "director": []}
    prevKill = None
    walls = None
    walls_map = None
    t0 = tend = None
    cpu = worst = 0.0
    gcuts = 0
    gprev = None
    subj_time = subj_seen = target_seen = target_n = follow = too_near = 0
    size, dists, cam_speed, turn, jolt, shots, short = [], [], [], [], [], [], {}
    prevPose = None
    prevSpeed = None
    shotStart = lastId = lastView = None
    static_ticks = static_inview = crowd_ticks = crowd_static = crowd_seen = 0
    shown = []        # (time, uid of the director's player) of the last seconds, for `body`
    wasIn = {}
    body = body_late = 0.0
    lastNow = None
    crowd_looks = crowd_fixed = 0
    unknown = 0   # kills of which last_kill's killer or killed could not be found among the players
    out = []
    for ln in lines_of(path):
        if b"\t" not in ln:
            continue
        ts, raw = ln.split(b"\t", 1)
        try:
            frame = json.loads(raw)
        except ValueError:
            continue
        now = datetime.strptime(ts.decode()[:26], "%Y-%m-%d %H:%M:%S.%f").timestamp()
        players = D.players_of(frame)
        inmap = [p for p in players if p.inmap]
        # a player leaving the map while others stay was killed 6.7 s before: was it on screen as a body?
        for p in players:
            if wasIn.get(p.uid) and not p.inmap and inmap:
                body += sum(dt for t, uid, dt in shown if uid == p.uid and now - 6.7 <= t <= now - 0.3)
                body_late += sum(dt for t, uid, dt in shown if uid == p.uid and now - 4.2 <= t <= now - 0.3)
            wasIn[p.uid] = p.inmap
        if len(players) < 2 or not inmap:
            if prevPose is not None:
                director.lost()   # as the recorder does when play stops
                prevPose = prevSpeed = None
            lastNow = None
            continue
        if walls is None or walls_map != frame.get("map_name"):
            walls_map = frame.get("map_name")
            walls = D.Walls(walls_map)
        c = time.perf_counter()
        director.tick(frame, now)
        el = time.perf_counter() - c
        cpu += el
        worst = max(worst, el)
        step = min(0.2, now - lastNow) if lastNow is not None else 1 / 30
        lastNow = now
        live = [p for p in players if p.live]
        real = (tuple(frame["player"]["vr_position"]), tuple(frame["player"]["vr_forward"]))
        if gprev is not None and math.dist(real[0], gprev) > 3.0:
            gcuts += 1
        gprev = real[0]
        vis = {"game": {p.uid for p in live if in_cone(real[0], real[1], p, walls)}}
        # a crowd: 4 or more living players of both teams within 14 m of their middle
        crowd = False
        if len(live) >= 4:
            mid = tuple(sum(p.pos[i] for p in live) / len(live) for i in range(3))
            near = [p for p in live if D._dist(p.pos, mid) < 14.0]
            crowd = len(near) >= 4 and len({p.team for p in near}) == 2
            if crowd and director.ticks % 15 == 0:  # could one of the game's fixed cameras show it?
                crowd_looks += 1
                crowd_fixed += director.best_static(live, {p.uid: 1.0 for p in live}) is not None
        pose = director.pose
        if pose is not None:
            camId = pose[5]
            link.answerAt = now - link.frame / 2  # (a frame of the game begins half a frame from now)
            sent = link.work_out(pose, now)
            cam, fwd, fovy = (sent["px"], sent["py"], sent["pz"]), forward_of(sent), sent["fovy"]
            vis["director"] = {p.uid for p in live if in_frame(cam, fwd, fovy, p, walls)}
            static = director.view is not None and director.view[0] == "static"
            if static:
                static_ticks += 1
                static_inview += len(vis["director"])
            if crowd:
                crowd_ticks += 1
                crowd_static += static
                crowd_seen += len(vis["director"])
            subj = next((p for p in players if p.uid == director.subject), None)
            if subj is not None:
                shown.append((now, subj.uid, step))
                subj_time += 1
                subj_seen += in_frame(cam, fwd, fovy, subj, walls)
                d = D._len(D._sub(subj.pos, cam))
                dists.append(d)
                too_near += d < 1.2
                size.append(1.8 / (2 * math.tan(fovy / 2) * max(1.0, d)))
                sc = director.scores.get(subj.uid)
                enemy = next((p for p in live if sc and p.uid == sc[1]), None)
                if enemy is not None and sc[2]:
                    target_n += 1
                    target_seen += enemy.uid in vis["director"]
            shown = [s for s in shown if now - s[0] <= 8.0]
            if camId != lastId:
                if shotStart is not None:
                    shots.append(now - shotStart)
                    if now - shotStart < 2.0:
                        was = lastView
                        if was == director.view:
                            why = "the same view from another place"
                        elif was is not None and was[0] == "trail" and not any(p.uid == was[1] for p in live):
                            why = "its player died or left"
                        elif was is not None and was[0] == "static":
                            why = "fixed camera given up"
                        else:
                            why = "another view chosen"
                        short[why] = short.get(why, 0) + 1
                shotStart, lastId = now, camId
                prevSpeed = None
            elif prevPose is not None and 0 < now - prevPose[1] < 0.1:
                dt = now - prevPose[1]
                v = D._len(D._sub(cam, prevPose[0])) / dt
                cam_speed.append(v)
                was = prevPose[2]  # (the angle by the cross product: exact for small angles, see camera_test.angle)
                cross = (fwd[1] * was[2] - fwd[2] * was[1], fwd[2] * was[0] - fwd[0] * was[2], fwd[0] * was[1] - fwd[1] * was[0])
                turn.append(math.degrees(math.atan2(D._len(cross), fwd[0] * was[0] + fwd[1] * was[1] + fwd[2] * was[2])) / dt)
                if prevSpeed is not None:
                    jolt.append(abs(v - prevSpeed))
                prevSpeed = v
            lastView = director.view
            prevPose = (cam, now, fwd)
        else:
            vis["director"] = set()
            follow += 1
            prevPose = prevSpeed = None
        for key in stats:
            s = stats[key]
            s["ticks"] += 1
            s["none"] += not vis[key]
            s["inview"] += len(vis[key])
            recent[key].append((now, vis[key]))
            recent[key] = [r for r in recent[key] if now - r[0] <= 1.5]
        kill = frame.get("last_kill")
        if isinstance(kill, dict) and prevKill is not None and kill != prevKill:
            killer, killed = D.named(players, kill.get("killer")), D.named(players, kill.get("killed"))
            unknown += killer is None or killed is None
            for key in stats:
                uids = set().union(*[v for _, v in recent[key]])
                stats[key]["kills"] += 1
                a, b = killer is not None and killer.uid in uids, killed is not None and killed.uid in uids
                stats[key]["seen"] += a or b
                stats[key]["both"] += a and b
        if isinstance(kill, dict):
            prevKill = kill
        t0 = t0 or now
        tend = now
    dur = (tend - t0) if t0 else 0
    g, d = stats["game"], stats["director"]
    c = director.counts
    n = max(1, d["ticks"])
    d.update(dur=dur, body=body, body_late=body_late, follow=follow / n,
             still=sum(v < 0.2 for v in cam_speed) / max(1, len(cam_speed)),
             cuts=c["cameras"], static=static_ticks / n, crowd=crowd_ticks / n,
             crowd_static=crowd_static / max(1, crowd_ticks), turn99=q(turn, .99), subj=subj_seen / max(1, subj_time),
             jolt=q(jolt, .99), dist=q(dists, .5))
    if verbose and dur:
        name = os.path.basename(os.path.dirname(path)) + " " + os.path.basename(path)[1:20]
        why = {k[5:]: v for k, v in c.items() if k.startswith("cut: ") and v}
        out.append(f"{name}: {dur:.0f}s in play, {g['kills']} kills ({unknown} of them with a player that could not be "
                   f"found), {max(len(D.players_of(frame)), 0)} players at the end")
        out.append(f"   game camera:  kills shown {g['seen']}/{g['kills']} (killer and victim {g['both']}), no player in view "
                   f"{100 * g['none'] / n:.0f}%, players in view {g['inview'] / n:.1f}, a cut every {dur / max(1, gcuts):.1f}s")
        out.append(f"   director:     kills shown {d['seen']}/{d['kills']} (killer and victim {d['both']}), no player in view "
                   f"{100 * d['none'] / n:.0f}% (the follow view, where it is not known what shows: {100 * follow / n:.0f}%), players "
                   f"in view {d['inview'] / n:.1f}, a cut every {dur / max(1, c['cameras']):.1f}s (shots: median "
                   f"{q(shots, .5):.1f}s, p10 {q(shots, .1):.1f}s; under 2 s: {short or 'none'}); {c['subjects']} trail views "
                   f"({c.get('turned', 0)} had by turning, no cut), {c['static']} fixed-camera views ({c.get('crowd', 0)} for a crowd); "
                   f"cuts within a view: {why or 'none'}; a wall made the camera come nearer {c.get('nearer', 0)} times")
        out.append(f"                 its player in the picture {100 * subj_seen / max(1, subj_time):.0f}% of the time, the "
                   f"enemy it aims at {100 * target_seen / max(1, target_n):.0f}%; body on screen {body:.0f}s ({body_late:.0f}s of it "
                   f"later than 2.5 s after the death); camera to player median {q(dists, .5):.1f} m (p10 {q(dists, .1):.1f}, p90 "
                   f"{q(dists, .9):.1f}; under 1.2 m {100 * too_near / max(1, subj_time):.1f}%), its height in the picture median "
                   f"{100 * q(size, .5):.0f}%")
        out.append(f"                 camera stands {100 * d['still']:.0f}% of the time; speed median {q(cam_speed, .5):.1f} m/s, "
                   f"p90 {q(cam_speed, .9):.1f}, p99 {q(cam_speed, .99):.1f}; jolt {q(jolt, .99):.2f}; turning median "
                   f"{q(turn, .5):.0f} deg/s, p90 {q(turn, .9):.0f}, p99 {q(turn, .99):.0f}; fixed cameras {100 * static_ticks / n:.0f}% "
                   f"of the time ({static_inview / max(1, static_ticks):.1f} players in the picture); a crowd {100 * crowd_ticks / n:.0f}% "
                   f"of the time, on a fixed camera for {100 * crowd_static / max(1, crowd_ticks):.0f}% of that "
                   f"({crowd_seen / max(1, crowd_ticks):.1f} players in the picture; one of the game's fixed cameras could show it "
                   f"{100 * crowd_fixed / max(1, crowd_looks):.0f}% of the time); {1000 * cpu / n:.2f} ms per tick, worst {1000 * worst:.0f} ms")
    return g, d, "\n".join(out)


def fullest(per):
    """The `per` fullest matches of each map (most players present for 2 minutes or more, then most kills) among
    the replays recorded before the recorder moved the camera itself - from the match reports."""
    rows = []
    for f in glob.glob(os.path.join(ecranked_paths.subdir("matches"), "*.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                m = json.load(fh)
        except (OSError, ValueError):
            continue
        replay = m.get("replay")
        if not replay or not os.path.isfile(replay) or os.path.getmtime(replay) >= OWN_CAMERA_FROM:
            continue
        players = sum(1 for p in m.get("players") or [] if (p.get("present_seconds") or 0) > 120)
        kills = sum(int((p.get("stats") or {}).get("kills") or 0) for p in m.get("players") or [])
        rows.append((m.get("map"), -players, -kills, replay))
    out = []
    for mapname in MAPS.values():
        out += [r[3] for r in sorted(r for r in rows if r[0] == mapname)[:per]]
    return out or newest(per)  # (no match reports here: the newest replays instead)


def newest(per):
    out = []
    for folder in MAPS:
        files = [f for f in glob.glob(os.path.join(A.replay_root(), folder, "*.echoreplay"))
                 if os.path.getmtime(f) < OWN_CAMERA_FROM]
        out += sorted(files, key=os.path.getmtime, reverse=True)[:per]
    return out


def main():
    args = sys.argv[1:]
    if args and os.path.isfile(args[0]):
        paths = args
    elif args and args[0] == "--newest":
        paths = newest(int(args[1]) if len(args) > 1 else 2)
    else:
        paths = fullest(int(args[0]) if args else 2)
    if not paths:
        print(f"No replays to compare: none in {A.replay_root()} (<map>/*.echoreplay) recorded before "
              f"{datetime.fromtimestamp(OWN_CAMERA_FROM):%Y-%m-%d %H:%M}.\nReplays the ECRanked recorder made after that "
              "have this camera in them, not the game's own, so the two cannot be compared in them.\nTo run over a replay "
              "all the same (the director's own numbers still hold), name it:  python camera_sim.py <replay> ...")
        return
    tot = {"game": [0, 0, 0], "director": [0, 0, 0]}
    extra = dict(dur=0.0, body=0.0, body_late=0.0, cuts=0, still=[], static=[], follow=[], crowd_static=[], turn99=[],
                 subj=[], jolt=[], dist=[])
    if len(paths) > 1:  # one process per replay (a replay takes about a minute)
        import multiprocessing
        with multiprocessing.Pool(min(len(paths), max(1, (os.cpu_count() or 2) - 2), 8)) as pool:
            results = pool.map(run, paths)
    else:
        results = [run(p) for p in paths]
    for g, d, text in results:
        print(text)
        for key, s in (("game", g), ("director", d)):
            tot[key][0] += s["seen"]
            tot[key][1] += s["kills"]
            tot[key][2] += s["both"]
        if d["dur"]:
            extra["dur"] += d["dur"]
            extra["body"] += d["body"]
            extra["body_late"] += d["body_late"]
            extra["cuts"] += d["cuts"]
            for k in ("still", "static", "follow", "crowd_static", "turn99", "subj", "jolt", "dist"):
                extra[k].append(d[k])
    for key in tot:
        print("TOTAL %-9s kills shown %d/%d = %.0f%%, with killer and victim %d = %.0f%%" % (
            key, tot[key][0], tot[key][1], 100 * tot[key][0] / max(1, tot[key][1]), tot[key][2],
            100 * tot[key][2] / max(1, tot[key][1])))
    if extra["still"]:
        avg = lambda k: sum(extra[k]) / len(extra[k])  # noqa: E731
        print(f"TOTAL director  a cut every {extra['dur'] / max(1, extra['cuts']):.1f}s; camera stands {100 * avg('still'):.0f}% "
              f"of the time, {avg('dist'):.1f} m from its player (median), jolt {avg('jolt'):.2f}; its player in the picture "
              f"{100 * avg('subj'):.0f}%; fixed cameras {100 * avg('static'):.0f}% of the time ({100 * avg('crowd_static'):.0f}% of "
              f"the time there is a crowd); follow view {100 * avg('follow'):.0f}%; body on screen {extra['body']:.0f}s "
              f"({extra['body_late']:.0f}s late) of {extra['dur']:.0f}s; fastest turning (p99) {max(extra['turn99']):.0f} deg/s")


if __name__ == "__main__":
    main()
