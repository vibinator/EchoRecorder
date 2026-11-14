"""Turn a raw EchoEventLog file + the match's replay into a clean per-match events file.

    python decode_events.py                      all matches that have an event log (see APICapture.log) -> events/<SessionID>.json
    python decode_events.py <events.jsonl> <replay.echoreplay> [out.json]

The replay only labels events: each player's user id / name / weapon / tacmod at the time of an event. It never sets the
clock and never changes or checks a count. Nothing here duplicates the replay: only the events the replay does not
contain are written (shots, ability use, heal bubbles, kills with exact times, other message counts).

Clock: each run of the game writes a clock line with the real time at which its event clock started. Logs from before
that use the time the recorder launched the game, which is good to about 2 s. A log with neither, or where it is not
clear which run belongs to the match, is not decoded: nothing is written and the reason is logged. The raw log is kept.

Decoded so far (all verified against replays of real matches; see reference/message_layouts.csv):
  R15NetDamageablePlayerKilled  +0x08 u64 weapon symbol, +0x10 u32 killed id, +0x14 u32 killer id
                                (id: low 16 bits = playerid, high 16 bits = slot generation, +1 each time the slot is re-used)
  R15NetGameFireGun             +0x14 3xf32 muzzle position, +0x20 f32 =1, +0x24 3xf32 aim point, +0x30 f32 per-weapon
                                value (rifle 11, assault 9, smg 6, magnum 50, scout ~55-60, rocket 30, blaster 2),
                                +0x34 u32 shooter playerid, +0x38 u64 shot id
  R15NetAbilityActivate         u32 playerid, u32 1 = tacmod switched on / 0 = switched off
  R15NetGameActivateHealBubbleMsg  +0x10 u32 playerid who used it
  R15StunPlayerMsg              u32 stunned playerid, u32 stunner playerid, f32 stun seconds (1.75)
"""
import bisect
import collections
import datetime
import glob
import json
import os
import re
import struct
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
LEGACY_EVENT_DIR = os.path.join(os.environ.get("LOCALAPPDATA", ""), "EchoEventLog")  # where older versions logged
import sys  # noqa: E402
sys.path.insert(0, HERE)  # also works under python -I
import ecranked_paths  # noqa: E402

OUT_DIR = ecranked_paths.subdir("events")
COMPLETE_WITHIN_S = 90  # events ending up to this long before the last replay frame still count as complete (post-match screens)
CLOCK_MATCHES_LAUNCH_S = 60  # the DLL loads as the game is launched: a clock line further than this from the launch is another run
RUN_RESTART_S = 5  # in a log without clock lines, t going back by more than this means a new run (process id re-used)
GAP_BRIDGE_S = 300  # an event inside a capture gap up to this long is still labelled when the same account held the slot on both sides
EVENT_DIR = ecranked_paths.subdir("eventlogs", legacy=LEGACY_EVENT_DIR, pattern="events-*.jsonl")  # raw logs of the game


def event_file(pid):
    """The raw event log of game process pid (new location first, then the old one for games started earlier).
    A plain log wins over a compressed one: if both exist, the plain one is the newer (process ids get re-used)."""
    plain = [os.path.join(folder, f"events-{pid}.jsonl") for folder in (EVENT_DIR, LEGACY_EVENT_DIR)]
    for candidates in (plain, [p + ".gz" for p in plain]):
        found = [p for p in candidates if os.path.isfile(p)]
        if found:
            return max(found, key=os.path.getsize)  # the longest copy is the most complete
    return None
SYMBOLS = os.path.join(ecranked_paths.subdir("reference"), "data", "hash_lookup.json")  # hex -> name: local copy of github.com/Dualgame/echo-symbols (CC0)


def load_symbols():
    """The echo-symbols names are the only source of names: a value that is not in them stays as hex."""
    try:
        with open(SYMBOLS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def read_replay(path):
    """times, frames ({playerid: player}), playerid -> name. path: one replay, or a match's parts oldest first."""
    times, frames, names = [], [], {}
    for part in ([path] if isinstance(path, str) else path):
        with zipfile.ZipFile(part) as z:
            with z.open(z.namelist()[0]) as fh:
                for line in fh:
                    stamp, _, body = line.partition(b"\t")
                    if not body.strip():
                        continue
                    try:
                        d = json.loads(body)
                    except ValueError:
                        continue
                    t = datetime.datetime.fromisoformat(stamp.decode().strip()).timestamp()
                    players = {p["playerid"]: p for tm in d.get("teams", [])[:2] for p in tm.get("players", [])}
                    for pid, p in players.items():
                        names[pid] = p["name"]
                    times.append(t)
                    frames.append(players)
    return times, frames, names


def read_runs(path):
    """The runs of the game in one raw log (more than one if the process id was re-used): [(wall_s or None, events)].
    wall_s is the real time at which the run's event clock was 0, from its clock line."""
    runs, last_t = [], None
    with ecranked_paths.open_event_log(path) as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("name") == ecranked_paths.CLOCK_LINE_NAME:
                wall = d.get("wall_ms")
                runs.append((wall / 1000.0 if isinstance(wall, (int, float)) and wall > 0 else None, []))
                last_t = None
                continue
            t = d["t"] / 1000.0
            if not runs or (runs[-1][0] is None and last_t is not None and t < last_t - RUN_RESTART_S):
                runs.append((None, []))  # clock lines mark their own runs, so this is only for logs without them
            runs[-1][1].append((t, d["name"], d["sym"], bytes.fromhex(d["hex"]), d["size"]))
            last_t = t
    return runs


def choose_clock(runs, launch):
    """(events, seconds to add to t, source, None) for the run of this match, or (None, None, None, why not).
    launch: when the recorder started this game (Unix seconds), if known. The replay plays no part in this."""
    if not runs:
        return None, None, None, "the log is empty"
    clocked = [r for r in runs if r[0] is not None]
    if launch is not None:
        near = [r for r in clocked if abs(r[0] - launch) <= CLOCK_MATCHES_LAUNCH_S]
        if len(near) == 1:
            return near[0][1], near[0][0], "dll", None
        if near:
            return None, None, None, f"{len(near)} clock lines are close to the launch time"
        if clocked:
            return None, None, None, "no clock line is close to the launch time"
        if len(runs) == 1:
            return runs[0][1], launch, "launch_time", None
        return None, None, None, f"{len(runs)} runs without clock lines"
    if len(runs) == 1 and clocked:
        return runs[0][1], runs[0][0], "dll", None
    if clocked:
        return None, None, None, f"{len(runs)} runs and no launch time to tell them apart"
    return None, None, None, "no clock line and no launch time"


AWARDS_MSG = "R15NetTopAwardsMsg"  # sent once at the end of a match: who got MVP and the other end-of-match awards


def parse_awards(b, sym):
    """The end-of-match awards from an R15NetTopAwardsMsg payload (1 + 72*N bytes, verified on 311 messages 2026-11-09):
    u8 N; u64 award symbol[N]; u64 stat symbol[N]; i64 value[N]; i64 playerid[N]; u32 playerid with generation[N];
    i16 team[N]; char name[N][32]; then 2*N bytes of leftover memory. An award nobody earned has playerid -1 and is
    skipped. Returns [] when the payload is not of that shape, so nothing is guessed."""
    if not b or len(b) != 1 + 72 * b[0]:
        return []
    n, o = b[0], 1
    award = struct.unpack_from(f"<{n}Q", b, o); o += 8 * n
    stat = struct.unpack_from(f"<{n}Q", b, o); o += 8 * n
    value = struct.unpack_from(f"<{n}q", b, o); o += 8 * n
    pid = struct.unpack_from(f"<{n}q", b, o); o += 8 * n
    gen = struct.unpack_from(f"<{n}I", b, o); o += 4 * n
    team = struct.unpack_from(f"<{n}h", b, o); o += 2 * n
    out = []
    for i in range(n):
        if pid[i] < 0:
            continue
        name = b[o + 32 * i:o + 32 * (i + 1)].split(b"\0", 1)[0].decode("utf-8", "replace")
        out.append({"award": sym.get(f"0x{award[i]:016x}", f"0x{award[i]:016x}"), "stat": sym.get(f"0x{stat[i]:016x}", f"0x{stat[i]:016x}"),
                    "value": value[i], "player": pid[i], "slot_generation": gen[i] >> 16,
                    "team": {0: "blue", 1: "orange"}.get(team[i], str(team[i])), "name": name})
    return out


def decode(event_path, replay_path, out_path, session, launch_times=None, log=print):
    """event_path: one raw log, or a list of them (a match can have several game processes after a relaunch; each log has
    its own clock). launch_times: {log path: Unix seconds when that game was launched}. log: where the reason goes when
    the file is not written. Returns True if the file was written; if not, an existing file is left as it is."""
    sym = load_symbols()
    paths = [event_path] if isinstance(event_path, str) else list(event_path)
    events, off, sources = [], None, set()
    for path in paths:
        raw, o, source, why = choose_clock(read_runs(path), (launch_times or {}).get(path))
        if why:
            log(f"{session}: events not saved, clock not trusted for {os.path.basename(path)}: {why}")
            return False
        events += [(et + o, name, symbol, b, size) for et, name, symbol, b, size in raw]
        off = o if off is None else off
        sources.add(source)
    if not events:
        log(f"{session}: events not saved, the raw log has no events")
        return False
    times, frames, names = read_replay(replay_path)
    if not times:
        log(f"{session}: events not saved, the replay has no frames")
        return False
    events.sort(key=lambda e: e[0])

    def frame_at(t):
        i = min(max(bisect.bisect_left(times, t), 0), len(times) - 1)
        return frames[i]

    def who(pid, t):
        """(userid, name) of playerid pid at time t. Slots are reused when players leave, so this is looked up in the
        replay frame at that time (a few seconds either way if the player is not in that exact frame). Inside a capture
        gap (game relaunch) the slot counts as known only if the SAME account held it in the last frame before the gap and
        the first frame after it."""
        for dt in (0, -2, 2, -5, 5):
            p = frame_at(t + dt).get(pid)
            if p:
                return str(p["userid"]), p["name"]
        i = bisect.bisect_left(times, t)
        before = frames[i - 1].get(pid) if 0 < i <= len(frames) else None
        after = frames[i].get(pid) if i < len(frames) else None
        if before and after and str(before["userid"]) == str(after["userid"]) and times[i] - times[i - 1] <= GAP_BRIDGE_S:
            return str(after["userid"]), after["name"]
        return None, names.get(pid)

    def slot(value):
        """A player slot from a message id: None for 0xFFFF, which the game uses for 'nobody' (the map itself stunned or
        killed someone, a player who already left)."""
        value &= 0xFFFF
        return None if value == 0xFFFF else value

    def who_or_nobody(pid, t):
        return (None, None) if pid is None else who(pid, t)

    out, counts, others, awards = [], collections.Counter(), {}, []
    # how much of the match do the events cover? (a log cut short must never be mistaken for a complete one)
    allT = [e[0] for e in events]
    coverage = {"events_from": datetime.datetime.fromtimestamp(min(allT)).isoformat(timespec="seconds"),
                "events_to": datetime.datetime.fromtimestamp(max(allT)).isoformat(timespec="seconds"),
                "replay_from": datetime.datetime.fromtimestamp(times[0]).isoformat(timespec="seconds"),
                "replay_to": datetime.datetime.fromtimestamp(times[-1]).isoformat(timespec="seconds"),
                "missing_seconds_at_end": max(0, round(times[-1] - max(allT))),
                "complete": times[-1] - max(allT) <= COMPLETE_WITHIN_S}
    for t, name, symbol, b, size in events:
        if name == "R15NetDamageablePlayerKilled" and size >= 24:
            w, killed, killer = struct.unpack_from("<QII", b, 8)
            killedGen, killerGen = killed >> 16, killer >> 16  # high 16 bits = how often the slot was re-used
            killed, killer = slot(killed), slot(killer)
            ku, kn = who_or_nobody(killer, t)
            vu, vn = who_or_nobody(killed, t)
            out.append({"t": t, "type": "kill", "killer": killer, "killer_userid": ku, "killer_name": kn,
                        "killed": killed, "killed_userid": vu, "killed_name": vn, "killer_slot_generation": killerGen,
                        "killed_slot_generation": killedGen,
                        "weapon": sym.get(f"0x{w:016x}", f"0x{w:016x}"), "weapon_hex": f"0x{w:016x}"})
        elif name == "R15NetGameFireGun" and size >= 64:
            shooter = struct.unpack_from("<I", b, 0x34)[0] & 0xFFFF
            uid, nm = who(shooter, t)
            p = frame_at(t).get(shooter, {})
            out.append({"t": t, "type": "shot", "shooter": shooter, "shooter_userid": uid, "shooter_name": nm,
                        "weapon": p.get("Weapon"), "muzzle": [round(x, 3) for x in struct.unpack_from("<3f", b, 0x14)],
                        "aim_point": [round(x, 3) for x in struct.unpack_from("<3f", b, 0x24)],
                        "weapon_value": round(struct.unpack_from("<f", b, 0x30)[0], 3), "shot_id": str(struct.unpack_from("<Q", b, 0x38)[0])})
        elif name == "R15NetAbilityActivate" and size >= 8:
            pid, on = struct.unpack_from("<II", b, 0)
            pid &= 0xFFFF
            uid, nm = who(pid, t)
            p = frame_at(t).get(pid, {})
            out.append({"t": t, "type": "ability_on" if on else "ability_off", "player": pid, "userid": uid, "name": nm,
                        "tacmod": p.get("TacMod")})
        elif name == "R15StunPlayerMsg" and size >= 12:
            victim, stunner, seconds = struct.unpack_from("<IIf", b, 0)
            victim, stunner = slot(victim), slot(stunner)
            vu, vn = who_or_nobody(victim, t)
            su, sn = who_or_nobody(stunner, t)  # stunner None = stunned by the map, not by a player
            p = frame_at(t).get(stunner, {}) if stunner is not None else {}
            out.append({"t": t, "type": "stun", "stunned": victim, "stunned_userid": vu, "stunned_name": vn,
                        "stunner": stunner, "stunner_userid": su, "stunner_name": sn, "seconds": round(seconds, 3),
                        "stunner_ordnance": p.get("Ordnance"), "stunner_weapon": p.get("Weapon")})
        elif name == "R15NetGameActivateHealBubbleMsg" and size >= 20:
            pid = struct.unpack_from("<I", b, 0x10)[0] & 0xFFFF
            uid, nm = who(pid, t)
            out.append({"t": t, "type": "heal_bubble", "player": pid, "userid": uid, "name": nm})
        elif name == AWARDS_MSG and parse_awards(b, sym):
            for a in parse_awards(b, sym):  # the userid comes from the replay; the name in the message is kept as sent
                a["userid"] = who(a["player"], t)[0]
                awards.append({"t": t, **a})
        else:  # not decoded (yet): keep counts, sizes and sample payloads so nothing new is lost
            key = name or symbol
            counts[key] += 1
            o = others.setdefault(key, {"symbol": symbol, "count": 0, "sizes": [], "samples": []})
            o["count"] += 1
            if size not in o["sizes"] and len(o["sizes"]) < 8:
                o["sizes"].append(size)
            if len(o["samples"]) < 3:
                o["samples"].append(b[:128].hex())
    for e in out + awards:
        e["time"] = datetime.datetime.fromtimestamp(e["t"]).isoformat(timespec="milliseconds")
        e["t"] = round(e["t"], 3)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"format": "ecranked.events", "schema_version": 1, "session": session, "clock_offset_s": off, "clock_source": "dll" if sources == {"dll"} else "launch_time", "clock_quality": "exact" if sources == {"dll"} else "approximate",
                   "kills_matched": 0, "logs_used": len(paths), "logs_unaligned": 0, "coverage": coverage,
                   "events": out, "awards": awards, "other_messages_seen": dict(counts.most_common()), "other_messages": others}, f)
    kinds = collections.Counter(e["type"] for e in out)
    print(f"{session}: {len(out)} events {dict(kinds)}, {len(awards)} awards -> {out_path}")
    return True


def output_is_stale(path):
    """True when the file is missing or was written by an older version (no coverage field)."""
    try:
        with open(path, encoding="utf-8") as f:
            return "coverage" not in json.load(f)
    except (OSError, ValueError):
        return True


def has_clock_source(path):
    """True for a file already decoded with a known clock: a rebuild must not replace it."""
    try:
        with open(path, encoding="utf-8") as f:
            return "clock_source" in json.load(f)
    except (OSError, ValueError):
        return False


def find_replay(session):
    found = sorted(glob.glob(r"E:\ECRanked\Replays\*\*" + session + "*.echoreplay"), key=os.path.basename)
    return found[-1] if found else None  # a restart can split a match: names start with the time, so this is the latest part


def recorder_log():
    """APICapture.log: next to this program, or in dist\\ when running from the source folder."""
    for p in (os.path.join(HERE, "APICapture.log"), os.path.join(os.path.dirname(HERE), "dist", "APICapture.log")):
        if os.path.isfile(p):
            return p
    return None


LOG_LINE_RE = re.compile(r"^(\d{4}-\d\d-\d\d) \[(\d\d:\d\d:\d\d)\].*Event log: process (\d+) -> match ([0-9A-Fa-f-]{36})")


def logged_runs():
    """session -> {raw log path: launch time} from APICapture.log, so logs of an earlier recorder run are found too."""
    log = recorder_log()
    found = {}
    if not log:
        return found
    with open(log, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = LOG_LINE_RE.search(line)
            path = event_file(m.group(3)) if m else None
            if path:
                launched = datetime.datetime.fromisoformat(f"{m.group(1)} {m.group(2)}").timestamp()
                found.setdefault(m.group(4), {})[path] = launched
    return found


def main():
    if len(sys.argv) >= 3:
        session = re.search(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f-]{27}", sys.argv[2])
        out = sys.argv[3] if len(sys.argv) > 3 else os.path.join(OUT_DIR, (session.group(0) if session else "match") + ".json")
        decode(sys.argv[1], sys.argv[2], out, session.group(0) if session else "")
        return
    if not recorder_log():
        print("APICapture.log not found - nothing to do")
        return
    force = "--rebuild" in sys.argv  # re-decode files made by the old kill-matching clock
    force_all = "--rebuild-all" in sys.argv  # re-decode every match (after the decoder learned a new message)
    for session, launches in logged_runs().items():  # a match can have several game processes (relaunch)
        out = os.path.join(OUT_DIR, session + ".json")
        replay = find_replay(session)
        if replay and (output_is_stale(out) or force_all or (force and not has_clock_source(out))):
            decode(list(launches), ecranked_paths.replay_parts(session, replay), out, session, launch_times=launches)


if __name__ == "__main__":
    main()
