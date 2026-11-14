"""One JSON file per match with every player's stats, keyed by userid (name and playerid(s) stored with it).

    python match_report.py                    build matches/<SessionID>.json for every match in combat_stats/ (backfill)
    python match_report.py <SessionID|replay> build one match

Output: matches/<SessionID>.json
  session_id, map, started, ended, duration_s, frames, replay, events_file
  outcome: {blue_rounds, orange_rounds, blue_points, orange_points, winner (round-based maps only), winner_source,
            round_changes [ {time, blue_rounds, orange_rounds} ], payload_pushes [ {from, to, seconds, max_checkpoint,
            max_distance} ] (payload maps), final_timers}
  players: [ {userid, name, names_used, playerids, team, present_from, present_to, present_seconds, loadouts,
              stats {kills, assists, deaths, eliminations, damage, damage_taken, damage_taken_raw,
                     objective_eliminations, objective_damage, objective_time, hill_captures, hill_defends},
              derived {kd, kills_per_min, damage_per_min},
              events {shots, shots_by_weapon, kills_by_weapon, deaths_by_weapon, tacmod_activations, heal_bubbles,
                      stuns_given, stuns_received, self_kills}   (null when the match has no event log),
              segments [ {playerid, from, to} ] } ]
  teams: {blue: {...totals}, orange: {...totals}}

Spectators (the third team in /session) are never included. A playerid is only meaningful inside one match and is
reused when someone leaves, so players are identified by userid; one userid may have used several playerids.
When a slot is taken over by a new player and still shows the previous occupant's totals, those are subtracted.
"""
import collections
import datetime
import glob
import json
import os
import re
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)  # also works under python -I
import ecranked_paths  # noqa: E402

OUT_DIR = ecranked_paths.subdir("matches")
EVENTS_DIR = ecranked_paths.subdir("events")
STATS_DIR = ecranked_paths.subdir("combat_stats")
STAT_KEYS = ("kills", "assists", "deaths", "eliminations", "damage", "damage_taken", "damage_taken_raw",
             "objective_eliminations", "objective_damage", "objective_time", "hill_captures", "hill_defends")
LIVE_ONLY_STATS = ("current_elimination_streak", "elimination_death_ratio")  # can go down: kept in the replay, no match total
BEST_OF_STATS = ("best_elimination_streak",)  # a player's best across slots, not a sum; no team total
TEAM_NAMES = ("blue", "orange")
SAMPLE_EVERY = 3  # frames
MAX_COMPLETE_GAP_S = 90  # same allowance as decode_events.COMPLETE_WITHIN_S
GAP_SECONDS = 5  # frames further apart than this = the capture had a gap (frames normally come 30 times a second)


def report_is_stale(path):
    """True when the report is missing or was written by an older version (no events_complete field)."""
    try:
        with open(path, encoding="utf-8") as f:
            return "events_complete" not in json.load(f)
    except (OSError, ValueError):
        return True


def find_replay(session):
    found = sorted(glob.glob(r"E:\ECRanked\Replays\*\*" + session + "*.echoreplay"), key=os.path.basename)
    return found[-1] if found else None  # a restart can split a match: names start with the time, so this is the latest part


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def read_segments(replay_paths):
    """Walk the replay parts in order as one capture; returns (meta, segments). A segment is one userid in one playerid
    slot without a break. Parts continue each other just as a game relaunch inside one file does."""
    segments, current = [], {}
    meta = {"map": None, "first": None, "last": None, "frames": 0, "spectators": set(), "gaps": [],
            "score": None, "round_changes": [], "payload": [], "timers": None}  # the match outcome, see outcome()
    lastStats = {}  # playerid -> stats of the previous (closed) occupant
    for replay_path in ([replay_paths] if isinstance(replay_paths, str) else replay_paths):
        partLast, meta["last"] = meta["last"], None  # to measure the time between this part and the one before
        with zipfile.ZipFile(replay_path) as z:
            with z.open(z.namelist()[0]) as fh:
                for n, line in enumerate(fh):
                    stamp, _, body = line.partition(b"\t")
                    if not body.strip():
                        continue
                    meta["frames"] += 1
                    if n % SAMPLE_EVERY:
                        continue
                    try:
                        d = json.loads(body)
                    except ValueError:
                        continue
                    t = datetime.datetime.fromisoformat(stamp.decode().strip()).timestamp()
                    if meta["last"] is None and partLast is not None:
                        meta["gaps"].append(round(t - partLast))
                    elif meta["last"] is not None and t - meta["last"] > GAP_SECONDS:
                        meta["gaps"].append(round(t - meta["last"]))  # a gap inside one file (relaunch, or combined parts)
                    meta["map"] = meta["map"] or d.get("map_name")
                    meta["first"] = meta["first"] or t
                    meta["last"] = t
                    note_outcome(meta, d, t)
                    teams = d.get("teams", [])
                    for p in (teams[2]["players"] if len(teams) > 2 else []):
                        meta["spectators"].add(str(p.get("userid")))
                    here = {}
                    for ti, tm in enumerate(teams[:2]):
                        for p in tm.get("players", []):
                            if p.get("stats") is not None:
                                here[p["playerid"]] = (ti, p)
                    for pid in list(current):  # slot left, or someone else took it
                        if pid not in here or str(here[pid][1]["userid"]) != current[pid]["userid"]:
                            seg = current.pop(pid)
                            lastStats[pid] = seg["last"]
                            segments.append(seg)
                    for pid, (ti, p) in here.items():
                        # every numeric stat the game sends, not only the known ones: a new stat must not be dropped
                        stats = {k: v for k, v in p["stats"].items()
                                 if isinstance(v, (int, float)) and not isinstance(v, bool) and k not in LIVE_ONLY_STATS}
                        seg = current.get(pid)
                        if seg is None:
                            # A slot that was used earlier in this match shows the previous occupant's totals (if the game did not
                            # reset them) or zeros (if it did): either way that is not this player's, so it is the baseline.
                            # A slot seen for the first time starts at 0.
                            base = dict(stats) if pid in lastStats else None
                            seg = current[pid] = {"playerid": pid, "userid": str(p["userid"]), "name": p["name"], "from": t, "to": t,
                                                  "teams": collections.Counter(), "base": base or {},
                                                  "last": stats, "weapons": set(), "tacmods": set(), "ordnance": set()}
                        seg["to"] = t
                        seg["teams"][ti] += 1
                        seg["last"] = {k: max(stats.get(k, 0), seg["last"].get(k, 0)) for k in set(stats) | set(seg["last"])}
                        for field, key in (("weapons", "Weapon"), ("tacmods", "TacMod"), ("ordnance", "Ordnance")):
                            if p.get(key):
                                seg[field].add(p[key])
        if meta["last"] is None:  # a part with no readable frame
            meta["last"] = partLast
    segments += list(current.values())
    return meta, segments


PAYLOAD_RESET_FRACTION = 0.25  # the payload's distance falling to under this fraction of its best = a new push (next half)


def note_outcome(meta, d, t):
    """Keep what one /session frame says about the match score (round-based maps) or the payload (payload maps)."""
    blue, orange = d.get("blue_round_score"), d.get("orange_round_score")
    if isinstance(blue, int) and isinstance(orange, int):
        if meta["score"] is not None and (blue, orange) != meta["score"][:2]:
            meta["round_changes"].append((t, blue, orange))
        meta["score"] = (blue, orange, d.get("blue_points"), d.get("orange_points"))
    payload = d.get("payload")
    if isinstance(payload, dict) and isinstance(payload.get("distance"), (int, float)):
        dist, checkpoint = payload["distance"], payload.get("checkpoint") if isinstance(payload.get("checkpoint"), int) else 0
        pushes = meta["payload"]
        if not pushes or (pushes[-1]["max_distance"] > 30 and dist < pushes[-1]["max_distance"] * PAYLOAD_RESET_FRACTION):
            pushes.append({"from": t, "to": t, "max_checkpoint": checkpoint, "max_distance": dist})
        push = pushes[-1]
        push["to"], push["max_checkpoint"], push["max_distance"] = t, max(push["max_checkpoint"], checkpoint), max(push["max_distance"], dist)
    if isinstance(d.get("timers"), dict):
        meta["timers"] = {k: v for k, v in d["timers"].items() if isinstance(v, (int, float))}


def outcome(meta):
    """The match result as far as the replay shows it. Round-based maps (dyson, combustion) give a winner from the round
    score; payload maps (gauss, fission) only show the payload's progress per push, so winner stays null there."""
    score = meta["score"]
    out = {"blue_rounds": None, "orange_rounds": None, "blue_points": None, "orange_points": None,
           "winner": None, "winner_source": None,
           "round_changes": [{"time": _iso(t), "blue_rounds": b, "orange_rounds": o} for t, b, o in meta["round_changes"]],
           "payload_pushes": [{"from": _iso(p["from"]), "to": _iso(p["to"]), "seconds": round(p["to"] - p["from"]),
                               "max_checkpoint": p["max_checkpoint"], "max_distance": round(p["max_distance"], 3)}
                              for p in meta["payload"]] or None,
           "final_timers": meta["timers"]}
    if score:
        out["blue_rounds"], out["orange_rounds"] = score[0], score[1]
        out["blue_points"] = round(score[2], 3) if isinstance(score[2], (int, float)) else None
        out["orange_points"] = round(score[3], 3) if isinstance(score[3], (int, float)) else None
        if score[0] != score[1] and max(score[0], score[1]) >= 2:
            out["winner"], out["winner_source"] = ("blue" if score[0] > score[1] else "orange"), "round_score"
    return out


def derived_stats(stats, seconds):
    """Rates a reader would otherwise work out by hand. null when the player was present too briefly to be meaningful."""
    kills, deaths, damage = stats.get("kills", 0), stats.get("deaths", 0), stats.get("damage", 0.0)
    minutes = seconds / 60.0
    return {"kd": round(kills / max(deaths, 1), 3),
            "kills_per_min": round(kills / minutes, 3) if seconds >= 30 else None,
            "damage_per_min": round(damage / minutes, 3) if seconds >= 30 else None}


def event_totals(events_path):
    """userid -> counters, from events/<SessionID>.json (made by decode_events.py)."""
    try:
        with open(events_path, encoding="utf-8") as f:
            events = json.load(f).get("events", [])
    except (OSError, ValueError):
        return None
    tot = collections.defaultdict(lambda: {"shots": 0, "shots_by_weapon": collections.Counter(),
                                           "kills_by_weapon": collections.Counter(), "deaths_by_weapon": collections.Counter(),
                                           "tacmod_activations": 0, "heal_bubbles": 0, "stuns_given": 0, "stuns_received": 0,
                                           "self_kills": 0})
    for e in events:
        k = e["type"]
        if k == "shot" and e.get("shooter_userid"):
            t = tot[e["shooter_userid"]]
            t["shots"] += 1
            t["shots_by_weapon"][e.get("weapon") or "?"] += 1
        elif k == "kill":
            if e.get("killer_userid") and e.get("killer_userid") == e.get("killed_userid"):
                tot[e["killer_userid"]]["self_kills"] += 1  # the game counts these as deaths, not kills
            elif e.get("killer_userid"):
                tot[e["killer_userid"]]["kills_by_weapon"][e["weapon"]] += 1
            if e.get("killed_userid"):
                tot[e["killed_userid"]]["deaths_by_weapon"][e["weapon"]] += 1
        elif k == "ability_on" and e.get("userid"):
            tot[e["userid"]]["tacmod_activations"] += 1
        elif k == "heal_bubble" and e.get("userid"):
            tot[e["userid"]]["heal_bubbles"] += 1
        elif k == "stun":
            if e.get("stunner_userid"):
                tot[e["stunner_userid"]]["stuns_given"] += 1
            if e.get("stunned_userid"):
                tot[e["stunned_userid"]]["stuns_received"] += 1
    return tot


def build(session, replay_path=None, out_path=None):
    replay_path = replay_path or find_replay(session)
    if not replay_path:
        print(f"{session}: replay not found - skipped")
        return None
    parts = ecranked_paths.replay_parts(session, replay_path)
    meta, segments = read_segments(parts)
    eventsFile = os.path.join(EVENTS_DIR, session + ".json")
    events = event_totals(eventsFile)
    try:
        with open(eventsFile, encoding="utf-8") as f:
            evDoc = json.load(f)
        coverage, awards = evDoc.get("coverage"), evDoc.get("awards")  # awards: None in events files from before 2026-11-09
    except (OSError, ValueError):
        coverage, awards = None, None
    players = {}
    for seg in segments:
        pl = players.setdefault(seg["userid"], {"userid": seg["userid"], "name": seg["name"], "names_used": [], "playerids": [],
                                                "teams": collections.Counter(), "from": seg["from"], "to": seg["to"],
                                                "stats": collections.defaultdict(int), "segments": [],
                                                "weapons": set(), "tacmods": set(), "ordnance": set()})
        pl["name"] = seg["name"]  # the name used last
        if seg["name"] not in pl["names_used"]:
            pl["names_used"].append(seg["name"])
        if seg["playerid"] not in pl["playerids"]:
            pl["playerids"].append(seg["playerid"])
        pl["teams"].update(seg["teams"])
        pl["from"], pl["to"] = min(pl["from"], seg["from"]), max(pl["to"], seg["to"])
        for k in seg["last"]:
            gained = max(seg["last"][k] - seg["base"].get(k, 0), 0)
            pl["stats"][k] = max(pl["stats"][k], gained) if k in BEST_OF_STATS else pl["stats"][k] + gained
        pl["segments"].append({"playerid": seg["playerid"], "from": _iso(seg["from"]), "to": _iso(seg["to"])})
        for field in ("weapons", "tacmods", "ordnance"):
            pl[field] |= seg[field]
    out_players, teams = [], {n: collections.defaultdict(int, {k: 0 for k in STAT_KEYS}) for n in TEAM_NAMES}

    def ordered(d):  # known stats first (fixed order), any new ones after them
        keys = [k for k in STAT_KEYS if k in d] + sorted(k for k in d if k not in STAT_KEYS)
        return {k: (round(d[k], 3) if isinstance(d[k], float) else d[k]) for k in keys}

    for uid, pl in players.items():
        team = TEAM_NAMES[pl["teams"].most_common(1)[0][0]]
        stats = ordered(pl["stats"])
        for k, v in pl["stats"].items():
            if k not in BEST_OF_STATS:
                teams[team][k] += v
        ev = None
        if events is not None:
            e = events.get(uid)
            ev = {"shots": 0, "shots_by_weapon": {}, "kills_by_weapon": {}, "deaths_by_weapon": {}, "tacmod_activations": 0,
                  "heal_bubbles": 0, "stuns_given": 0, "stuns_received": 0, "self_kills": 0} if e is None else {
                k: (dict(v) if isinstance(v, collections.Counter) else v) for k, v in e.items()}
        out_players.append({
            "userid": uid, "name": pl["name"], "names_used": pl["names_used"], "playerids": pl["playerids"], "team": team,
            "present_from": _iso(pl["from"]), "present_to": _iso(pl["to"]), "present_seconds": round(pl["to"] - pl["from"]),
            "loadouts": {"weapons": sorted(pl["weapons"]), "tacmods": sorted(pl["tacmods"]), "ordnance": sorted(pl["ordnance"])},
            "stats": stats, "derived": derived_stats(stats, round(pl["to"] - pl["from"])), "events": ev,
            # the game's own end-of-match awards (mvp, medic, sniper ...); null = events file too old to know
            "awards": None if awards is None else [a["award"] for a in awards if a.get("userid") == uid],
            "segments": pl["segments"]})
    out_players.sort(key=lambda p: (p["team"], -p["stats"].get("kills", 0), p["name"].lower()))
    for n in TEAM_NAMES:
        teams[n] = ordered(teams[n])
    report = {"format": "ecranked.match", "schema_version": 1, "session_id": session, "map": meta["map"], "started": _iso(meta["first"]), "ended": _iso(meta["last"]),
              "duration_s": round(meta["last"] - meta["first"]), "frames": meta["frames"], "replay": replay_path,
              "events_file": eventsFile if events is not None else None,
              # a long gap between replay parts means events were missed there, even if each part's events are whole
              "events_complete": None if coverage is None else bool(coverage.get("complete")) and not any(g > MAX_COMPLETE_GAP_S for g in meta["gaps"]),
              "spectators_excluded": len(meta["spectators"]), "outcome": outcome(meta),
              "awards": None if awards is None else [{k: a.get(k) for k in ("award", "stat", "value", "userid", "name", "player", "team", "time")} for a in awards],
              "players": out_players, "teams": teams}
    if len(parts) > 1:
        report["replay_parts"] = parts
    if meta["gaps"]:
        report["capture_gaps_s"] = meta["gaps"]
    out_path = out_path or os.path.join(OUT_DIR, session + ".json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    print(f"{session}: {len(out_players)} players, {meta['map']} -> {out_path}")
    return report


def main():
    if "--rebuild" in sys.argv:  # rebuild every report from its replay (after the decoder or the format changed)
        for folder in sorted(glob.glob(os.path.join(STATS_DIR, "*"))):
            session = os.path.basename(folder)
            if re.fullmatch(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f-]{27}", session):
                build(session)
        return
    if len(sys.argv) > 1:
        arg = sys.argv[1]
        m = re.search(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f-]{27}", arg)
        build(m.group(0), arg if arg.lower().endswith(".echoreplay") else None)
        return
    for folder in sorted(glob.glob(os.path.join(STATS_DIR, "*"))):
        session = os.path.basename(folder)
        if re.fullmatch(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f-]{27}", session) and report_is_stale(os.path.join(OUT_DIR, session + ".json")):
            build(session)


if __name__ == "__main__":
    main()
