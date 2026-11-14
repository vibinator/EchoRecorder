"""End-to-end checks for the whole recorder pipeline.   python e2e_test.py [--quick]

Layers: A source health, B decoders on synthetic data, C integrity of the real data, D reproducibility,
E new-item detection, F paths, G the live system. Prints PASS / FAIL / WARN lines and a summary; exit code 1 on any FAIL.
Nothing here modifies real data: tests that write use a scratch data root (ECRANKED_DIR).
"""
import collections
import datetime
import glob
import importlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
ROOT = r"E:\ECRanked"
SCRATCH = tempfile.mkdtemp(prefix="ecranked_e2e_")
os.environ["ECRANKED_DIR"] = SCRATCH  # every write in this process goes to the scratch root
R = collections.Counter()
FAILS = []
# Problems in old real data, accepted by the owner on 2026-11-05 (the files are protected, so they are not repaired).
# They show as warnings. Anything not listed here still fails.
KNOWN_DATA_ISSUES = {
    "EA955969-4E53-4C07-AD62-1E013D22C9F3": "written by an older version: events file has no coverage, report has no events_complete",
    "38600D09-29B4-4F25-A74E-D6F9DE6C76DA": "no combat_stats folder",
    "5B053CA0-7B84-4FD7-BF18-99CBB568AE35": "no combat_stats folder",
}


def check(name, ok, detail="", warn=False):
    status = "PASS" if ok else ("WARN" if warn else "FAIL")
    R[status] += 1
    if status != "PASS":
        FAILS.append((status, name, detail))
    print(f"[{status}] {name}" + (f"  - {detail}" if detail and status != "PASS" else ""))
    return ok


def section(title):
    print(f"\n=== {title}")


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- A. source health
def layer_a():
    section("A. source health")
    files = sorted(glob.glob(os.path.join(HERE, "*.py")))
    bad = []
    for f in files:
        r = subprocess.run([sys.executable, "-I", "-m", "py_compile", f], capture_output=True, text=True)
        if r.returncode:
            bad.append((os.path.basename(f), r.stderr.strip()[-200:]))
    check(f"all {len(files)} scripts compile", not bad, str(bad))
    env = dict(os.environ, PYTHONPATH=HERE)
    for mod in ("ecranked_paths", "decode_events", "match_report", "discoveries", "reference_lookup", "upgrade_formats",
                "APICapture", "build_reference"):
        r = subprocess.run([sys.executable, "-c", f"import {mod}"], capture_output=True, text=True, env=env, cwd=SCRATCH)
        check(f"import {mod}", r.returncode == 0, r.stderr.strip()[-300:])
    check("no stray syntax warnings in the bundle bootstrap", "SyntaxWarning" not in subprocess.run(
        [sys.executable, "-W", "error", "-c", "import ast,sys;ast.parse(open(sys.argv[1],encoding='utf-8').read())",
         os.path.join(HERE, "dist", "APICaptureGUI.py")], capture_output=True, text=True).stderr)


# ---------------------------------------------------------------- B. decoders with synthetic data
def make_replay(path, session, frames):
    """frames: list of (timestamp, /session dict)"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        lines = [f"{ts}\t{json.dumps(d)}" for ts, d in frames]
        z.writestr(f"{session}.echoreplay", "\n".join(lines) + "\n")


def player(pid, uid, name, kills=0, deaths=0, damage=0.0, **kw):
    stats = {"kills": kills, "assists": 0, "deaths": deaths, "damage": damage, "damage_taken": 0.0, "damage_taken_raw": 0.0,
             "eliminations": kills, "objective_eliminations": 0, "objective_damage": 0.0, "objective_time": 0.0,
             "hill_captures": 0, "hill_defends": 0}
    stats.update(kw)
    return {"playerid": pid, "userid": uid, "name": name, "Weapon": "rifle", "TacMod": "heal", "Ordnance": "det", "Arm": "Right",
            "stats": stats}


def frame(t, teams, last_kill=None, map_name="mpl_combat_test"):
    d = {"sessionid": "AAAAAAAA-1111-2222-3333-444444444444", "map_name": map_name, "teams": teams,
         "last_kill": last_kill or {"killer": "", "killed": "", "killed_with": ""}}
    return (datetime.datetime.fromtimestamp(t).isoformat(sep=" "), d)


def layer_b():
    section("B. decoders on synthetic data")
    from reference_lookup import csymbol64
    check("CSymbol64 matches the repo's test vector", csymbol64("mpl_arena_a") == 0x576ED3F8428EBC4B)
    known = {"shotgun": 0x2fc487904a734284, "rocket": 0x41d2d5321928020a, "scout": 0xe32dc7c9da8051a4, "det": 0xc8e8d0b1a894e7fe}
    check("CSymbol64 reproduces weapon hashes", all(csymbol64(n) == v for n, v in known.items()))
    check("echo-symbols names the 6 formerly unknown weapons", all(
        load(os.path.join(ROOT, "reference", "data", "hash_lookup.json")).get(h) == n for h, n in (
            ("0xe32dc7c8d08948b5", "rifle"), ("0x41d2ca3c1d2d1213", "magnum"), ("0x0f642a34f8d049ab", "blaster_cone"),
            ("0xc8e8d0b1a883efed", "smg"), ("0x03827748e8bedae7", "scout_aoe"), ("0x110f59bd67eba78d", "rocket_aoe"))))

    # synthetic match: slot 4 changes hands (generation 1), a spectator, one self-kill, a stun, a shot
    import decode_events
    import match_report
    os.makedirs(os.path.join(SCRATCH, "reference", "data"), exist_ok=True)
    shutil.copy(os.path.join(ROOT, "reference", "data", "hash_lookup.json"), os.path.join(SCRATCH, "reference", "data"))
    decode_events.SYMBOLS = os.path.join(SCRATCH, "reference", "data", "hash_lookup.json")
    base = time.time() - 1000
    A, B, C, SPEC = 111111111111111111, 222222222222222222, 333333333333333333, 999999999999999999
    frames = []
    for i in range(0, 600):
        t = base + i * 0.1
        if i < 300:
            blue = [player(1, A, "Alice", kills=min(i // 100, 2), damage=i * 1.0), player(4, B, "Bob", kills=0, damage=i * 0.5)]
        else:  # Bob leaves; Carol takes slot 4 and the slot still shows Bob's totals (not reset)
            blue = [player(1, A, "Alice", kills=2, damage=300.0 + (i - 300)), player(4, C, "Carol", kills=0, damage=149.5 + (i - 300) * 0.5)]
        orange = [player(2, 555555555555555555, "Dave", kills=0, deaths=0)]
        spec = [player(6, SPEC, "Observer")]
        lk = None
        if i >= 200:
            lk = {"killer": "Alice", "killed": "Dave", "killed_with": "0xe32dc7c8d08948b5"}
        if i >= 400:
            lk = {"killer": "Carol", "killed": "Carol", "killed_with": "det"}
        frames.append(frame(t, [{"team": "BLUE TEAM", "players": blue}, {"team": "ORANGE TEAM", "players": orange},
                                {"team": "SPECTATORS", "players": spec}], lk))
    session = "AAAAAAAA-1111-2222-3333-444444444444"
    # two folders deep: replay_parts() looks for other parts of a match in <root>\*\, and another test run's scratch
    # folder next to this one in Temp must not be found (it once doubled every total here)
    os.makedirs(os.path.join(SCRATCH, "b", "testmap"), exist_ok=True)
    replay = os.path.join(SCRATCH, "b", "testmap", f"[x] {session}.echoreplay")
    make_replay(replay, session, frames)
    # event log: kill Alice->Dave at 20s, self-kill Carol (slot 4, generation 1) at 40s, a shot, a stun
    ev = [{"t": 0, "sym": "0x0000000000000000", "name": "_clock", "peer": 0, "size": 0, "hex": "", "wall_ms": int(base * 1000)}]

    def msg(t_ms, name, sym, payload):
        ev.append({"t": t_ms, "sym": sym, "name": name, "peer": 0, "size": len(payload), "hex": payload.hex()})
    w = 0xe32dc7c8d08948b5
    msg(20000, "R15NetDamageablePlayerKilled", "0x01", struct.pack("<IfQII", 0x1dc28e, 1.2, w, 2, 1))
    msg(40000, "R15NetDamageablePlayerKilled", "0x01", struct.pack("<IfQII", 0x1dc28e, 1.2, 0xc8e8d0b1a894e7fe, 4 | (1 << 16), 4 | (1 << 16)))
    shot = struct.pack("<I4f3ff3ffI", 5, 0, 0, 0, 1, 10.0, 20.0, 30.0, 1.0, 1.0, 2.0, 3.0, 11.0, 1) + struct.pack("<Q", 18446744073709551615)
    msg(15000, "R15NetGameFireGun", "0x02", shot)
    msg(30000, "R15StunPlayerMsg", "0x03", struct.pack("<IIfI", 2, 1, 1.75, 0))
    msg(31000, "R15NetAbilityActivate", "0x04", struct.pack("<II", 1, 1))
    msg(33000, "R15UnknownThing", "0x0f642a34f8d049ab", b"\x01\x02\x03\x04")
    evlog = os.path.join(SCRATCH, "events-1.jsonl")
    with open(evlog, "w") as f:
        f.write("\n".join(json.dumps(e) for e in ev) + "\n")
    out_events = os.path.join(SCRATCH, "events_out.json")
    ok = decode_events.decode(evlog, replay, out_events, session)
    check("decode_events uses the log's own clock and writes the file", ok and os.path.isfile(out_events))
    d = load(out_events)
    check("the file records its clock source and quality", d.get("clock_source") == "dll" and d.get("clock_quality") == "exact" and d["kills_matched"] == 0, str(d.get("clock_source")))
    check("the clock line is not counted as a message", "_clock" not in d["other_messages_seen"], str(d["other_messages_seen"]))
    kinds = collections.Counter(e["type"] for e in d["events"])
    check("decoded event kinds are right", kinds == {"kill": 2, "shot": 1, "stun": 1, "ability_on": 1}, str(dict(kinds)))
    kills = [e for e in d["events"] if e["type"] == "kill"]
    check("kill 1: Alice -> Dave with weapon name 'rifle'", kills[0]["killer_name"] == "Alice" and kills[0]["killed_name"] == "Dave" and kills[0]["weapon"] == "rifle", str(kills[0]))
    check("slot generation bits are stripped and kept", kills[1]["killer"] == 4 and kills[1]["killer_slot_generation"] == 1, str(kills[1]))
    check("self-kill resolves to the slot's CURRENT occupant (Carol)", kills[1]["killer_userid"] == str(C) and kills[1]["killed_userid"] == str(C), str(kills[1]))
    shot_e = [e for e in d["events"] if e["type"] == "shot"][0]
    check("64-bit shot_id survives (as text)", shot_e["shot_id"] == "18446744073709551615", str(shot_e["shot_id"]))
    check("userids in events are text", all(isinstance(e.get("userid", e.get("shooter_userid", "0")), (str, type(None))) for e in d["events"]))
    check("undecoded message keeps a sample", d["other_messages"].get("R15UnknownThing", {}).get("samples") == ["01020304"], str(d["other_messages"]))
    check("events file passes its schema", schema_ok("events.schema.json", d))

    out_match = os.path.join(SCRATCH, "match_out.json")
    # point match_report at the synthetic events file
    match_report.EVENTS_DIR = SCRATCH
    shutil.copy(out_events, os.path.join(SCRATCH, session + ".json"))
    rep = match_report.build(session, replay, out_match)
    names = sorted(p["name"] for p in rep["players"])
    check("spectators are excluded", names == ["Alice", "Bob", "Carol", "Dave"] and rep["spectators_excluded"] == 1, str(names))
    byname = {p["name"]: p for p in rep["players"]}
    check("userid is text everywhere in the match report", all(isinstance(p["userid"], str) for p in rep["players"]))
    check("slot takeover: Bob keeps his totals, Carol only her own (baseline subtracted)",
          abs(byname["Bob"]["stats"]["damage"] - 149.5) < 2.0 and abs(byname["Carol"]["stats"]["damage"] - 149.5) < 2.0,
          f"Bob {byname['Bob']['stats']['damage']}, Carol {byname['Carol']['stats']['damage']}")
    check("both playerids/segments recorded for slot 4", byname["Bob"]["playerids"] == [4] and byname["Carol"]["playerids"] == [4])
    check("event counters land on the right account", byname["Carol"]["events"]["self_kills"] == 1 and byname["Alice"]["events"]["kills_by_weapon"].get("rifle") == 1, str(byname["Carol"]["events"]))
    check("team totals equal the sum of players", sum(p["stats"]["kills"] for p in rep["players"] if p["team"] == "blue") == rep["teams"]["blue"]["kills"])
    check("match report passes its schema", schema_ok("match.schema.json", rep))
    # a new, unknown stat must not be dropped
    for _, fr in frames:
        for tm in fr["teams"]:
            for p in tm["players"]:
                p["stats"]["brand_new_stat"] = 7
    make_replay(replay, session, frames)
    rep2 = match_report.build(session, replay, os.path.join(SCRATCH, "m2.json"))
    check("a brand-new numeric stat is kept in the report", rep2["players"][0]["stats"].get("brand_new_stat") == 7)
    split_match_tests(match_report, decode_events)
    clock_tests(decode_events, replay, session, ev, base)


def split_match_tests(match_report, decode_events):
    """A recorder restart mid match saves several replays of one match: the later part must not replace the earlier one."""
    s = "BBBBBBBB-1111-2222-3333-444444444444"
    folder = os.path.join(SCRATCH, "split", "somemap")
    os.makedirs(folder)
    t0 = 1793990000
    part = lambda name: os.path.join(folder, f"[{name}] {s}.echoreplay")

    def frames(start, kills):
        return [frame(start + i, [{"players": [player(1, 100, "Ann", kills=kills)] if kills is not None else []}, {"players": []}]) for i in range(6)]
    make_replay(part("2026-11-06 20-00-00"), s, frames(t0, 1))
    make_replay(part("2026-11-06 20-05-00"), s, frames(t0 + 300, None))  # rejoined as it ended: nobody is listed
    match_report.EVENTS_DIR = folder
    with open(os.path.join(folder, s + ".json"), "w", encoding="utf-8") as f:
        json.dump({"events": [], "coverage": {"complete": True}}, f)
    out = os.path.join(SCRATCH, "split.json")
    rep = match_report.build(s, part("2026-11-06 20-05-00"), out)
    check("an empty later part does not wipe the players of the earlier part", [p["name"] for p in rep["players"]] == ["Ann"], str(rep["players"]))
    check("the frames of every part are counted", rep["frames"] == 12, str(rep["frames"]))
    check("the parts and the gap between them are reported", len(rep["replay_parts"]) == 2 and rep["capture_gaps_s"] and rep["capture_gaps_s"][0] > 290, str(rep.get("capture_gaps_s")))
    check("a long gap between parts means the events are not complete", rep["events_complete"] is False)
    check("a split match report passes its schema", schema_ok("match.schema.json", rep))
    make_replay(part("2026-11-06 20-05-00"), s, frames(t0 + 300, 3))  # the game's counters carry on after the restart
    rep = match_report.build(s, part("2026-11-06 20-05-00"), out)
    check("totals shown again after a restart are not counted twice", rep["players"][0]["stats"]["kills"] == 3, str(rep["players"][0]["stats"]))
    times = decode_events.read_replay(ecranked_paths_parts(s, part("2026-11-06 20-05-00")))[0]
    check("event labels can use every part, in time order", len(times) == 12 and times == sorted(times))
    shutil.copy(part("2026-11-06 20-00-00"), part("2026-11-06 20-00-04"))  # old folders hold copies of a capture under other names
    check("a copy of a capture is not merged as another part", len(ecranked_paths_parts(s, part("2026-11-06 20-05-00"))) == 2)
    os.makedirs(os.path.join(SCRATCH, "split", "other"))
    only = os.path.join(SCRATCH, "split", "other", f"{s}.echoreplay")  # a name without a time, overlapping nothing
    make_replay(only, s, frames(t0 + 900, 5))
    check("parts are ordered by their frames, not their names", ecranked_paths_parts(s, part("2026-11-06 20-05-00"))[-1] == only)


def ecranked_paths_parts(session, path):
    import ecranked_paths
    return ecranked_paths.replay_parts(session, path)


def clock_tests(decode_events, replay, session, ev, base):
    """The event clock must come from the log itself, never from the replay. Nothing untrusted may be written."""
    saved, decode_events.SYMBOLS = decode_events.SYMBOLS, os.path.join(SCRATCH, "no_such_table.json")
    check("with no echo-symbols table there are no names at all: values stay as hex", decode_events.load_symbols() == {})
    decode_events.SYMBOLS = saved
    clock = ev[0]
    body = sorted(ev[1:], key=lambda e: e["t"])  # in time order, as in a real log: t going back means a new run

    def write_log(name, lines):
        path = os.path.join(SCRATCH, name)
        with open(path, "w") as f:
            f.write("\n".join(json.dumps(e) for e in lines) + ("\n" if lines else ""))
        return path

    def run(name, lines, launch=None):
        path = write_log(name + ".jsonl", lines)
        out = os.path.join(SCRATCH, name + ".json")
        said = []
        ok = decode_events.decode(path, replay, out, session, launch_times={path: launch} if launch is not None else None, log=said.append)
        return ok, out, " ".join(said)

    shots = [e for e in body if e["name"] == "R15NetGameFireGun"]
    ok, out, _ = run("no_kills", [clock] + shots)
    d = load(out) if ok else {"events": []}
    check("a match with no kills still gets a file, with its shots", ok and len(d["events"]) == 1 and d["events"][0]["type"] == "shot" and d["clock_source"] == "dll")
    check("a no-kill file passes its schema", ok and schema_ok("events.schema.json", d))

    kill = next(e for e in body if e["name"] == "R15NetDamageablePlayerKilled")
    ok, out, _ = run("repeat_kills", [clock] + [dict(kill, t=t) for t in (5000, 10000, 15000, 20000, 25000)])
    d = load(out) if ok else {"events": []}
    check("repeated identical kills keep their own times", ok and [round(e["t"] - base, 1) for e in d["events"]] == [5.0, 10.0, 15.0, 20.0, 25.0], str([e["t"] for e in d["events"]]))

    ok, out, why = run("no_clock", body)
    check("no clock line and no launch time: not written, reason given", ok is False and not os.path.exists(out) and "no clock line" in why, why)
    keep = os.path.join(SCRATCH, "keep.json")
    open(keep, "w").write("existing")
    p = write_log("keep.jsonl", body)
    decode_events.decode(p, replay, keep, session, log=lambda _: None)
    check("an untrusted log leaves an existing file as it is", open(keep).read() == "existing")

    ok, out, _ = run("launch_only", body, launch=base)
    d = load(out) if ok else {}
    check("an older log falls back to the launch time, marked approximate", ok and d["clock_source"] == "launch_time" and d["clock_quality"] == "approximate" and d["clock_offset_s"] == base)

    other = dict(clock, wall_ms=int((base - 5000) * 1000))
    ok, out, _ = run("two_runs", [other] + shots + [clock] + body, launch=base)
    d = load(out) if ok else {"events": []}
    check("re-used process id: the launch time picks this match's run", ok and abs(d["clock_offset_s"] - base) < 0.002 and len(d["events"]) == len(body) - 1, str(len(d["events"])))
    ok, _, why = run("two_runs_no_launch", [other] + shots + [clock] + body)
    check("re-used process id with no launch time: not written", ok is False and "runs" in why, why)
    ok, _, why = run("wrong_clock", [other] + body, launch=base)
    check("a clock line far from the launch time: not written", ok is False and "launch" in why, why)
    ok, _, why = run("empty", [clock])
    check("a log with no events: not written, reason given", ok is False and "no events" in why, why)

    # the same log with any last_kill values in the replay must give the same times: the clock does not read them
    ok, a, _ = run("clock_a", [clock] + body)
    os.makedirs(os.path.join(SCRATCH, "y", "testmap"), exist_ok=True)
    other_replay = os.path.join(SCRATCH, "y", "testmap", f"[y] {session}.echoreplay")
    with zipfile.ZipFile(replay) as z, zipfile.ZipFile(other_replay, "w", zipfile.ZIP_DEFLATED) as o:
        name = z.namelist()[0]
        rows = []
        for line in z.read(name).decode().splitlines():
            stamp, _, data = line.partition("\t")
            row = json.loads(data)
            row["last_kill"] = {"killer": "Dave", "killed": "Alice", "killed_with": "det"}
            rows.append(f"{stamp}\t{json.dumps(row)}")
        o.writestr(name, "\n".join(rows) + "\n")
    p = write_log("clock_b.jsonl", [clock] + body)
    b = os.path.join(SCRATCH, "clock_b.json")
    decode_events.decode(p, other_replay, b, session)
    check("event times do not depend on the replay's kills", [e["t"] for e in load(a)["events"]] == [e["t"] for e in load(b)["events"]])


def schema_ok(schema, doc):
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        check("jsonschema installed", False, "pip install jsonschema", warn=True)
        return True
    err = next(iter(Draft202012Validator(load(os.path.join(ROOT, "reference", "formats", schema))).iter_errors(doc)), None)
    if err:
        print("      schema error:", err.message[:160], list(err.path)[:5])
    return err is None


# ---------------------------------------------------------------- C. integrity of the real data
def layer_c():
    section("C. integrity of the real data in " + ROOT)
    matches = sorted(glob.glob(os.path.join(ROOT, "matches", "*.json")))
    check("there are match reports", len(matches) > 0, "none found")
    for name, pattern, schema in (("match reports", "matches/*.json", "match.schema.json"), ("event files", "events/*.json", "events.schema.json"),
                                  ("player stats files", "combat_stats/*/*.json", "player_stats.schema.json")):
        files = glob.glob(os.path.join(ROOT, *pattern.split("/")))
        bad = [os.path.basename(f) for f in files if not schema_ok(schema, load(f))]
        known = [b for b in bad if b[:-5] in KNOWN_DATA_ISSUES]
        new_bad = [b for b in bad if b not in known]
        check(f"{len(files)} {name} validate against {schema}", not new_bad, str(new_bad[:5]))
        if known:
            check(f"known {name} issue", False, str(known[:5]), warn=True)
    check("registry validates", schema_ok("discoveries.schema.json", load(os.path.join(ROOT, "discoveries", "discoveries.json"))))
    problems = collections.defaultdict(list)
    for mf in matches:
        r = load(mf)
        sid = r["session_id"]
        if os.path.basename(mf)[:-5] != sid:
            problems["file name != session_id"].append(sid)
        if not os.path.isfile(r["replay"]):
            problems["replay file missing"].append(sid)
        if r["events_file"] and not os.path.isfile(r["events_file"]):
            problems["events file missing"].append(sid)
        ids = [p["userid"] for p in r["players"]]
        if len(ids) != len(set(ids)):
            problems["duplicate userid in a match"].append(sid)
        if any(not re.fullmatch(r"\d+", str(i)) for i in ids):
            problems["userid not digits"].append(sid)
        if r["started"] > r["ended"]:
            problems["started after ended"].append(sid)
        for p in r["players"]:
            if p["present_from"] < r["started"] or p["present_to"] > r["ended"]:
                problems["player outside match time"].append(f"{sid[:8]} {p['name']}")
            if p["events"] is not None and r["events_file"] is None:
                problems["events without file"].append(sid)
        for team in ("blue", "orange"):
            for k, v in r["teams"][team].items():
                s = sum(p["stats"].get(k, 0) for p in r["players"] if p["team"] == team)
                if abs(s - v) > 0.01:
                    problems["team total != sum of players"].append(f"{sid[:8]} {team} {k}")
        # Replay stats, combat stats and events are kept separate on purpose: they may differ, and none of them checks another.
        stats_dir = os.path.join(ROOT, "combat_stats", sid)
        if not os.path.isdir(stats_dir) and r["players"]:  # a match joined as it ended has no players and so no stats files
            problems["known: no combat_stats folder" if sid in KNOWN_DATA_ISSUES else "no combat_stats folder"].append(sid)
        if r["events_file"]:
            try:
                ev = load(r["events_file"])["events"]
            except OSError:
                problems["events_file path does not exist"].append(sid)
                continue
            id_fields = {"kill": ("killer_userid", "killed_userid"), "shot": ("shooter_userid",), "ability_on": ("userid",), "ability_off": ("userid",),
                         "heal_bubble": ("userid",), "stun": ("stunned_userid", "stunner_userid")}
            cov = load(r["events_file"]).get("coverage")
            # events after the last frame (end screens: players already gone from the team lists) cannot be labelled
            span = (cov["replay_from"], cov["replay_to"]) if cov else (None, None)
            actor = {"killer_userid": "killer", "killed_userid": "killed", "shooter_userid": "shooter", "userid": "player",
                     "stunned_userid": "stunned", "stunner_userid": "stunner"}
            # not counted: slot 65535 / null = nobody (the map stunned or killed them), and ability_off sent as a player leaves
            unresolved = [e for e in ev if e["type"] != "ability_off"
                          and any(not e.get(k) and e.get(actor[k]) not in (None, 65535) for k in id_fields.get(e["type"], ()))
                          and (span[0] is None or span[0] <= e["time"][:19] <= span[1])]
            if unresolved:
                problems["events with no user id"].append(f"{sid[:8]} {len(unresolved)}")
            if cov is None:
                problems["known: events file has no coverage field" if sid in KNOWN_DATA_ISSUES else "events file has no coverage field"].append(sid)
            elif cov["complete"] != r.get("events_complete") and not (r.get("events_complete") is False and r.get("capture_gaps_s")):
                problems["events_complete differs from the events file"].append(sid)  # (a report may say False because of a capture gap)
            elif not cov["complete"]:
                problems["events cover only part of the match (data lost)"].append(f"{sid[:8]} missing {cov['missing_seconds_at_end']} s")
            wrong_team = [p["name"] for p in r["players"] if p["team"] not in ("blue", "orange")]
            if wrong_team:
                problems["bad team"].append(sid)
    if not problems:
        check("cross-file consistency of all matches", True)
    for what, items in problems.items():
        check(f"consistency: {what}", False, f"{len(items)}: {items[:4]}", warn=what.startswith("known:") or what in ("player outside match time", "events cover only part of the match (data lost)"))
    # matches with no decoded events (no raw log, or its clock was not trusted)
    no_events = [os.path.basename(f)[:8] for f in matches if load(f)["events_file"] is None]
    check(f"matches without decoded events: {len(no_events)} of {len(matches)}", True)
    # The account also plays: a match it joined after the recorder had started on it legitimately lists it as a player
    # (matches it is already playing in are skipped). So this is a warning with the matches named, not a failure.
    playing = [os.path.basename(f)[:8] for f in matches if "Vibinator" in [p["name"] for p in load(f)["players"]]]
    check("the recorder's own account appears as a player only where it really played", not playing, f"{len(playing)}: {playing[:6]}", warn=True)


# ---------------------------------------------------------------- D. reproducibility
def layer_d():
    section("D. reproducibility (rebuild from replays, compare with the stored files)")
    import match_report
    import decode_events
    import struct
    # end-of-match awards message: 2 awards, one of them earned by nobody (playerid -1) which must be skipped
    sym = {"0xc8e8d0b1a89df4fa": "mvp", "0x2dc7c9da8056b5e3": "score", "0x0000000000000001": "sniper", "0x0000000000000002": "CombatHeadshotKills"}
    msg = (struct.pack("<B", 2) + struct.pack("<2Q", 0xc8e8d0b1a89df4fa, 1) + struct.pack("<2Q", 0x2dc7c9da8056b5e3, 2)
           + struct.pack("<2q", 12713, 0) + struct.pack("<2q", 4, -1) + struct.pack("<2I", 4 | (1 << 16), 0xFFFFFFFF)
           + struct.pack("<2h", 1, -1) + b"JavaBava\0" + b"\x22\x3a" * 11 + b"\0" + b"\0" * 32 + b"\x5f\x41\x5f\x41")
    got = decode_events.parse_awards(msg, sym)
    check("awards: R15NetTopAwardsMsg decodes (name, slot, generation, team, value; unearned award skipped)",
          got == [{"award": "mvp", "stat": "score", "value": 12713, "player": 4, "slot_generation": 1, "team": "orange", "name": "JavaBava"}], str(got))
    check("awards: a payload of the wrong size decodes to nothing", decode_events.parse_awards(msg[:-1], sym) == [] and decode_events.parse_awards(b"", sym) == [])
    files = sorted(glob.glob(os.path.join(ROOT, "matches", "*.json")), key=os.path.getmtime)[-3:]
    for f in files:
        stored = load(f)
        out = os.path.join(SCRATCH, "rebuild_" + os.path.basename(f))
        match_report.EVENTS_DIR = os.path.join(ROOT, "events")
        again = json.loads(json.dumps(match_report.build(stored["session_id"], stored["replay"], out)))
        # fields added since the report was written (e.g. "outcome", "derived") are allowed; nothing else may differ
        same = {k: v for k, v in again.items() if k in stored}
        for p_new, p_old in zip(same.get("players", []), stored.get("players", [])):
            for k in list(p_new):
                if k not in p_old:
                    del p_new[k]
        check(f"rebuild of {stored['session_id'][:8]} equals the stored report", same == stored)


# ---------------------------------------------------------------- E. new-item detection
def layer_e():
    section("E. new-item detection")
    import discoveries
    discoveries.REGISTRY = os.path.join(SCRATCH, "disc", "r.json")
    discoveries.LOG = os.path.join(SCRATCH, "disc", "r.log")
    os.makedirs(os.path.dirname(discoveries.REGISTRY), exist_ok=True)
    session = "AAAAAAAA-1111-2222-3333-444444444444"
    base = time.time() - 100
    teams = [{"team": "BLUE TEAM", "players": [player(1, 1, "A")]}, {"team": "ORANGE TEAM", "players": []}, {"team": "SPECTATORS", "players": []}]
    r1 = os.path.join(SCRATCH, "d1.echoreplay")
    make_replay(r1, session, [frame(base + i, teams) for i in range(40)])
    n0 = discoveries.scan(session, r1, baseline=True)
    check("baseline scan flags nothing", n0 == [])
    check("a second identical scan flags nothing", discoveries.scan(session, r1) == [])
    teams2 = json.loads(json.dumps(teams))
    p = teams2[0]["players"][0]
    p["Weapon"], p["TacMod"], p["Ordnance"] = "plasma_cannon", "cloak", "nova"
    p["stats"]["healing"] = 5
    p["brand_new_field"] = 1
    fr = [frame(base + i, teams2, {"killer": "A", "killed": "B", "killed_with": "0x1234567890abcdef"}, "mpl_new_map") for i in range(40)]
    r2 = os.path.join(SCRATCH, "d2.echoreplay")
    make_replay(r2, session, fr)
    new = discoveries.scan(session, r2)
    flat = {f"{c}:{v}" for c, v, _ in new}
    for want in ("loadout:Weapon=plasma_cannon", "loadout:TacMod=cloak", "loadout:Ordnance=nova", "map:mpl_new_map",
                 "kill_weapon:0x1234567890abcdef", "session_fields:teams[].players[].stats.healing", "session_fields:teams[].players[].brand_new_field"):
        check(f"flags NEW {want}", want in flat, str(sorted(flat))[:200])
    check("new items are written to the log file", os.path.getsize(discoveries.LOG) > 0)
    ev = os.path.join(SCRATCH, "ev.jsonl")
    open(ev, "w").write(json.dumps({"t": 1, "sym": "0xabc", "name": "", "peer": 0, "size": 2, "hex": "0102"}) + "\n")
    new2 = discoveries.scan(session, r2, [ev])
    check("an unknown network message type is flagged", any(c == "message_type" for c, _, _ in new2), str(new2)[:150])
    ev2 = os.path.join(SCRATCH, "ev2.jsonl")
    open(ev2, "w").write(json.dumps({"t": 0, "sym": "0x0000000000000000", "name": "_clock", "peer": 0, "size": 0, "hex": "", "wall_ms": 1}) + "\n")
    check("a clock line is not reported as a new message type", not discoveries.collect_events(session, [ev2]))


# ---------------------------------------------------------------- F. paths
def layer_f():
    section("F. data paths")
    import ecranked_paths as P
    saved = os.environ.get("ECRANKED_DIR")
    missing = next(d for d in "QRSTUVWXYZ" if not os.path.exists(f"{d}:\\"))  # a drive letter this PC does not have
    os.environ["ECRANKED_DIR"] = f"{missing}:\\definitely\\not\\there"
    check("missing drive falls back to the app folder", P.data_root() == P.APP_DIR, f"{missing}: -> {P.data_root()}")
    os.environ["ECRANKED_DIR"] = saved
    legacy = os.path.join(SCRATCH, "legacy_x")
    os.makedirs(os.path.join(legacy, "sub"))
    open(os.path.join(legacy, "a.json"), "w").write("1")
    open(os.path.join(legacy, "sub", "b.json"), "w").write("2")
    P.IDLE_SECONDS = 0
    new = P.subdir("adopt_test", legacy=legacy)
    check("legacy files are moved (including sub-folders)", os.path.isfile(os.path.join(new, "a.json")) and os.path.isfile(os.path.join(new, "sub", "b.json")) and not os.path.exists(legacy))
    open(os.path.join(new, "a.json"), "w").write("keep me")
    os.makedirs(legacy)
    open(os.path.join(legacy, "a.json"), "w").write("old copy")
    P.subdir("adopt_test", legacy=legacy)
    check("migration never overwrites newer data", open(os.path.join(new, "a.json")).read() == "keep me")
    # a file a running program may still be writing must NOT be moved (this once lost 6 minutes of a match log)
    fresh_dir = os.path.join(SCRATCH, "fresh_legacy")
    os.makedirs(fresh_dir)
    open(os.path.join(fresh_dir, "live.jsonl"), "w").write("being written")
    P.IDLE_SECONDS = 600
    P.subdir("fresh_test", legacy=fresh_dir)
    check("a recently written file is left where it is", os.path.isfile(os.path.join(fresh_dir, "live.jsonl")) and not os.path.exists(os.path.join(SCRATCH, "fresh_test", "live.jsonl")))
    import upgrade_formats
    p = os.path.join(SCRATCH, "m_old.json")
    json.dump({"session_id": "x", "players": [{"userid": 1253331851049959565}]}, open(p, "w"))
    check("upgrade makes ids text", upgrade_formats.upgrade_match(p) and load(p)["players"][0]["userid"] == "1253331851049959565")
    check("upgrade is idempotent", not upgrade_formats.upgrade_match(p))
    import reference_lookup as L
    L.REF = os.path.join(ROOT, "reference")
    L._cache.clear()
    check("hex lookup: named hash", "rifle" in L.lookup("0xe32dc7c8d08948b5")[0])
    check("hex lookup: name -> hash", "0xe32dc7c8d08948b5" in " ".join(L.lookup("rifle")))
    check("hex lookup: code address", any("dispatcher" in x.lower() for x in L.lookup("f80860")))
    check("hex lookup: sound id", (not L._load()["sounds"]) or any("sound" in x.lower() for x in L.lookup(next(iter(L._load()["sounds"])).replace("0x", ""))), warn=True)
    check("hex lookup: nonsense is handled", L.lookup("zzzz-not-a-thing")[0] != "")
    # message hashes: our implementation vs the hashes the game itself computed
    sym = os.path.join(ROOT, "eventlogs", "symbols.csv")
    if os.path.isfile(sym):
        sys.path.insert(0, os.path.join(HERE, "..", "reverse_engineering", "tools"))
        try:
            import echohash as H
            rows = [l.strip().split(",", 2) for l in open(sym, encoding="utf-8").read().splitlines()[1:] if l.startswith("message,")]
            bad = [r for r in rows if f"0x{H.message_symbol(r[2]):016x}" != r[1]]
            check(f"message hashes: {len(rows)} names, all equal to the game's own values", not bad, str(bad[:3]))
        except ImportError:
            check("echohash available", False, "C:\\Tools\\re\\ref missing", warn=True)
    else:
        check("symbols.csv from the game available", False, "not found", warn=True)


# ---------------------------------------------------------------- G. the live system
def layer_g():
    section("G. live system")
    import psutil
    gui = [p for p in psutil.process_iter(["name", "cmdline", "create_time"]) if p.info["name"] and p.info["name"].lower().startswith("python") and any("APICaptureGUI" in c for c in (p.info["cmdline"] or []))]
    # The recorder's log: next to these scripts or in dist\ - whichever was written last. (On 2026-11-12 a test left
    # a few lines in a log next to the scripts, and for five hours these checks read that instead of the live one.)
    log = os.path.join(HERE, "APICapture.log")
    logs = [p for p in (log, os.path.join(os.path.dirname(HERE), "dist", "APICapture.log")) if os.path.isfile(p)]
    if logs:
        log = max(logs, key=os.path.getmtime)
    # the .exe may not be visible to this process, so recent log activity counts as well
    active = os.path.isfile(log) and time.time() - os.path.getmtime(log) < 300
    check("the recorder is running", len(gui) == 1 or active, f"{len(gui)} windows found, no log activity in the last 5 min", warn=True)
    if not os.path.isfile(log):  # the recorder may be running from another copy of the program
        try:
            other = os.path.join(gui[0].cwd(), "APICapture.log") if gui else ""  # the recorder is started from its own folder
        except Exception:
            other = ""
        log = other if other and os.path.isfile(other) else log
    if not os.path.isfile(log):
        check("recorder log found", False, "no APICapture.log next to this program or the running recorder", warn=True)
        lines = []
    else:
        lines = open(log, encoding="utf-8", errors="replace").read().splitlines()
    since = datetime.datetime.now() - datetime.timedelta(hours=3)
    recent = [l for l in lines if re.match(r"\d{4}-\d\d-\d\d \[", l) and datetime.datetime.strptime(l[:10] + " " + l[12:20], "%Y-%m-%d %H:%M:%S") > since]
    errs = [l for l in recent if "ERROR" in l or "Traceback" in l]
    check(f"no ERROR / Traceback in the log in the last 3 h ({len(recent)} lines)", not errs, "\n      ".join(e[:170] for e in errs[:6]))
    warns = [l for l in recent if "WARNING" in l and "Echo VR graphics" not in l]
    check(f"warnings in the last 3 h: {len(warns)}", not warns, "\n      ".join(w[:170] for w in warns[:4]), warn=True)
    new = [l for l in lines if " NEW " in l]
    check(f"'NEW' items reported by the recorder: {len(new)}", True)
    games = [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() in ("echovr1.exe", "echovr2.exe", "echovr3.exe", "echovr4.exe")]
    check(f"recorder games running now: {len(games)}", True)
    for g in games:
        try:
            mods = {m.path.split("\\")[-1] for m in g.memory_maps()}
        except psutil.Error:
            mods = set()
        check(f"game pid {g.pid} has the stats plugin loaded", "EchoCombatSessionStats.dll" in mods)
        check(f"game pid {g.pid} has the event logger loaded", "EchoEventLog.dll" in mods)
    # newest raw log: where is it, how big, are the noisy messages filtered?
    logs = sorted([p for folder in (os.path.join(ROOT, "eventlogs"), os.path.join(os.environ.get("LOCALAPPDATA", ""), "EchoEventLog"))
                   for ext in (".jsonl", ".jsonl.gz") for p in glob.glob(os.path.join(folder, "events-*" + ext))], key=os.path.getmtime)
    if logs:
        newest = logs[-1]
        check(f"newest raw event log ({os.path.basename(os.path.dirname(newest))}\\{os.path.basename(newest)}, {os.path.getsize(newest)/1e6:.1f} MB)", True)
        noisy = 0
        total = 0
        import ecranked_paths
        with ecranked_paths.open_event_log(newest) as f:
            for i, line in enumerate(f):
                if i > 20000:
                    break
                total += 1
                if b"PingEst" in line or b"PhysicsSim" in line or b"PlayerStateMsg" in line:
                    noisy += 1
        check("noise filter active in the newest log", noisy == 0 or total < 100, f"{noisy} noisy of {total}", warn=True)
        in_new = ROOT.lower() in newest.lower()
        check("newest raw log is in E:\\ECRanked\\eventlogs", in_new, newest, warn=True)
    # the running match: stats present on the live API
    import urllib.request
    for port in (6722, 6723, 6724, 6725):
        try:
            d = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/session", timeout=3))
        except Exception:
            continue
        ps = [p for tm in d.get("teams", [])[:2] for p in tm.get("players", [])]
        check(f"live /session on {port}: every player has the extra stats and last_kill exists", bool(ps) and all("stats" in p for p in ps) and "last_kill" in d, f"{len(ps)} players")
    # leftovers in the old folders
    for d in ("combat_stats", "matches", "events", "reference"):
        p = os.path.join(HERE, d)
        check(f"no data left in the old folder {d}\\", not os.path.isdir(p) or not any(os.scandir(p)), "will be moved at the next start", warn=True)
    stale = [os.path.basename(f) for f in glob.glob(os.path.join(ROOT, "matches", "*.json")) if load(f).get("format") != "ecranked.match"]
    check("all match reports have the current format marker", not stale, str(stale), warn=True)


# ---------------------------------------------------------------- H. capture and save behaviour, against a fake game API
def layer_h():
    section("H. capture / save behaviour")
    import http.server
    import threading
    import APICapture as A
    # The log file is kept open from one line to the next: opened for every line, on the network share the recorder
    # runs from, it froze the capture thread for seconds (2026-11-13).
    os.makedirs(SCRATCH, exist_ok=True)
    first, second = os.path.join(SCRATCH, "log_one.log"), os.path.join(SCRATCH, "log_two.log")
    for p in (first, second):
        if os.path.exists(p):
            os.remove(p)
    A.LOG_FILE = first
    # (Since 2026-11-14 a thread of its own writes it, so that no logging thread waits on the share: log_flush()
    # waits for it.)
    A.log("log test: first line")
    A.log_flush()
    held = A._logOpen[0]
    A.log("log test: second line")
    A.log_flush()
    with open(first, encoding="utf-8") as f:
        text = f.read()
    check("log lines are in the file once written, and the file stays open between them",
          text.count("first line") == 1 and text.count("second line") == 1 and held is not None and A._logOpen[0] is held,
          text[-200:])
    A.LOG_FILE = second
    A.log("log test: third line")
    A.log_flush()
    with open(second, encoding="utf-8") as f, open(first, encoding="utf-8") as g:
        check("... a log file changed is opened in its place", "third line" in f.read() and "third line" not in g.read())
    A.LOG_FILE = None
    A.log("log test: fourth line")
    A.log_flush()
    check("... and with no log file, none is kept open", A._logOpen[0] is None)
    # the point of the writer thread: a log line returns at once even while the file cannot be written
    A.LOG_FILE = first
    with A._logLock:  # holds the writer up, as a share that does not answer would
        t0 = time.time()
        for i in range(20):
            A.log(f"log test: line {i} while the file is held")
        took = time.time() - t0
    check("... logging does not wait for the file (20 lines while it is held up)", took < 0.5, f"{took:.3f} s")
    check("... and those lines are written once it is free", A.log_flush() and
          open(first, encoding="utf-8").read().count("while the file is held") == 20)
    A.LOG_FILE = None
    A.log_flush()
    A.WORK_DIR = os.path.join(SCRATCH, "work")
    A.REPLAY_ROOT = os.path.join(SCRATCH, "replays")
    os.makedirs(A.WORK_DIR, exist_ok=True)
    sid = "11111111-2222-3333-4444-555555555555"
    api = {"up": True, "n": 0}

    class Game(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            if not api["up"]:
                self.close_connection = True  # a game whose API has dropped
                return
            api["n"] += 1
            body = json.dumps({"sessionid": sid, "n": api["n"], **api.get("extra", {})}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Game)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    gamelog = os.path.join(SCRATCH, "game.log")
    A.KICK_CONFIRM, A.API_DOWN_GRACE = 1, 5

    def run(line, listed=True, script=None, other_ended=False):
        """Capture until it returns: (result, frames written, seconds from the API going down to returning)."""
        with open(gamelog, "w") as f:
            f.write("[x]: disconnecting matchmaker\n" if line else "[x]: all fine\n")
        api.update(up=True)
        A.stopEvent.clear()
        A.lastMatchEnd.clear()
        A.matchList.matches, A.matchList.updated = ({sid: {"game_status": "playing"}} if listed else {}), time.time()
        slot = A.Slot(0, "echovrTEST.exe")
        slot.port = server.server_address[1]
        slot.crash_reason = lambda: None
        slot.screen_error = lambda: None
        slot.game_logs = lambda: [gamelog]
        t = A.Track(sid)
        state, r = slot.get_session()
        downAt = {}
        over = threading.Event()  # set once the capture has returned: the rest of the script must not run into a later one

        def driver():
            time.sleep(0.4)
            for action, wait in script or [("down", 0)]:
                if over.is_set():
                    return
                if action == "down":
                    api["up"] = False
                    downAt.setdefault("t", time.time())
                    if other_ended:
                        A.lastMatchEnd[1] = time.time()
                elif action == "up":
                    api["up"] = True
                elif action == "stop":
                    A.stopEvent.set()
                over.wait(wait)
        threading.Thread(target=driver, daemon=True).start()
        path = os.path.join(SCRATCH, "capture.raw")
        with open(path, "wb") as f:
            result = A.capture(slot, t, r, f)
        over.set()
        took = time.time() - downAt["t"] if "t" in downAt else None
        A.stopEvent.clear()
        return result, t.frames, took

    result, frames, took = run(line=True)
    check("API down + disconnect line: relaunch after KICK_CONFIRM, not API_DOWN_GRACE",
          result[:2] == ("interrupted", "disconnected") and took < 3, f"{result} took {took}")
    check("frames before the disconnect were written", frames > 3, str(frames))
    result, _, took = run(line=False)
    check("API down, no disconnect line: still waits out API_DOWN_GRACE",
          result[:2] == ("interrupted", "stalled") and 4.5 < took < 7.5, f"{result} took {took}")
    result, _, took = run(line=True, listed=False)
    check("the match being over wins over the disconnect line", result[:2] == ("finished", "ended"), str(result))
    result, frames, _ = run(line=True, script=[("stop", 0)])
    check("disconnect line while the API answers: recording carries on", result[0] == "stopped" and frames > 3, f"{result} {frames}")
    result, frames, _ = run(line=True, script=[("down", 0.4), ("up", 1.5), ("stop", 0)])
    check("disconnect line + a blip shorter than KICK_CONFIRM: recording carries on",
          result[0] == "stopped" and frames > 30, f"{result} {frames}")
    result, _, took = run(line=False, other_ended=True)
    check("the existing kicked rule still works", result[1] == "kicked" and took < 3, f"{result} took {took}")

    # Take-over: slot 2's finished game went on into the match slot 1 records, and the server dropped slot 1's game.
    A.KICK_CONFIRM, A.TAKEOVER_CONFIRM = 4, 1
    A.jumpedInto[sid] = 0
    result, _, took = run(line=False)
    check("a flag set by the slot itself is ignored", result[1] == "stalled", f"{result} took {took}")
    A.jumpedInto[sid] = 1
    result, _, took = run(line=False)
    check("API down + another slot's game in this match: handed over after TAKEOVER_CONFIRM",
          result[:2] == ("interrupted", "kicked") and "takes over" in result[2] and took < 3, f"{result} took {took}")
    result, frames, _ = run(line=False, script=[("stop", 0)])
    check("another slot's game in this match while the API answers: recording carries on",
          result[0] == "stopped" and frames > 3, f"{result} {frames}")
    A.jumpedInto.clear()
    A.KICK_CONFIRM = 1
    api.update(up=True)
    A.matchList.matches, A.matchList.updated = {sid: {"game_status": "playing"}}, time.time()
    first, second = A.Slot(0, "echovrTEST1.exe"), A.Slot(1, "echovrTEST2.exe")
    second.port = server.server_address[1]  # its game is now in `sid`
    second.processes = lambda: [object()]
    second.screen_error = lambda: None
    d = A.Dispatcher([first, second])
    done, other = A.Track("99999999-2222-3333-4444-555555555555"), A.Track(sid)
    other.state, other.attempts, other.frames = "active", 1, 100
    d.tracks[sid] = other
    first.sessionId, second.sessionId = sid, done.sid
    check("match still recorded by the other slot: flagged, not taken",
          d.jumped_into(second, done) is None and A.jumpedInto.get(sid) == 1 and second.sessionId == done.sid,
          str(A.jumpedInto))
    A.POST_MATCH_HOLD, A.TAKEOVER_WAIT = 1, 6

    def hand_over():
        time.sleep(2.5)  # later than POST_MATCH_HOLD: the hold must wait for a pending hand-over
        with d.lock:
            first.sessionId, other.state = None, "interrupted"
    threading.Thread(target=hand_over, daemon=True).start()
    began = time.time()
    got = A.post_match_hold(second, done, lambda: d.jumped_into(second, done))
    took = time.time() - began
    check("once the other slot let go, the finished game takes the recording over",
          bool(got) and got[0] is other and A.session_id_of(got[1].content) == sid and other.state == "active"
          and other.attempts == 2 and second.sessionId == sid and second.inMatch and sid not in A.jumpedInto
          and 2 < took < 6, f"{got} took {took}")
    other.state, second.sessionId, second.inMatch = "done", done.sid, False
    check("a match that is already saved is not taken", d.jumped_into(second, done) is None and second.sessionId == done.sid)
    began = time.time()
    got = A.post_match_hold(second, done, lambda: d.jumped_into(second, done))
    check("nothing to take over: the hold ends after POST_MATCH_HOLD", got is None and time.time() - began < 3)
    A.POST_MATCH_HOLD, A.TAKEOVER_WAIT = 20, 15
    A.jumpedInto.clear()

    # Early close (ROOM_CLOSE_AFTER): a game whose players stand in the celebration room is closed before it leaves the
    # match by itself, but only while another slot has a match - so it never queues again into that slot's match.
    def players(pos, n=4):
        return {"teams": [{"players": [{"head": {"position": pos}} for _ in range(n)]}, {"players": []}]}
    inRoom, inPlay = players([187.0, -11.0, 30.0]), players([3.0, 1.0, -4.0])
    keep = A.ROOM_CLOSE_AFTER, A.ROOM_MIN_PLAY, A.CAMERA
    A.ROOM_CLOSE_AFTER, A.ROOM_MIN_PLAY, A.CAMERA = 1, 0, "game"  # "game": no camera requests to the fake game
    A.matchList.matches, A.matchList.updated = {sid: {"game_status": "playing"}}, time.time()
    wait = [("up", 3.5), ("stop", 0)]  # leave the capture alone for 3.5s, then stop it
    first.sessionId, second.sessionId = "99999999-2222-3333-4444-555555555555", None
    check("the test's dispatcher is the one capture() looks at", A.dispatchers == [d])
    api["extra"] = inRoom
    began = time.time()
    result, frames, _ = run(line=False, script=wait)
    took = time.time() - began
    check("players in the celebration room + another slot busy: closed after ROOM_CLOSE_AFTER",
          result[:3] == ("finished", "ended", A.EARLY_CLOSE) and 1 <= took < 3 and frames > 20, f"{result} took {took}")
    check("the early close counts as this slot's match end", 0 in A.lastMatchEnd)
    first.sessionId = None
    result, frames, _ = run(line=False, script=wait)
    check("players in the celebration room, no other slot busy: recording carries on to the end",
          result[0] == "stopped" and frames > 60, f"{result} {frames}")
    first.sessionId = "99999999-2222-3333-4444-555555555555"
    api["extra"] = inPlay
    result, frames, _ = run(line=False, script=wait)
    check("players in play + another slot busy: recording carries on", result[0] == "stopped" and frames > 60,
          f"{result} {frames}")
    api["extra"] = inRoom
    A.ROOM_CLOSE_AFTER = 0
    result, frames, _ = run(line=False, script=wait)
    check("ROOM_CLOSE_AFTER = 0 switches the early close off", result[0] == "stopped" and frames > 60, f"{result} {frames}")
    A.ROOM_CLOSE_AFTER, A.ROOM_MIN_PLAY, A.CAMERA = keep
    api.pop("extra", None)
    first.sessionId = None
    server.shutdown()

    # Read-ahead (Slot.get_session_paced). The fake answers like the live game was measured to on 2026-11-10: a request
    # is picked up at the game's next frame and answered the frame after, with that frame's number.
    slow = {"fps": 32.0, "up": True, "t0": time.perf_counter()}

    class SlowGame(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            if not slow["up"]:
                self.close_connection = True
                return
            if slow["fps"]:
                k = int((time.perf_counter() - slow["t0"]) * slow["fps"])
                time.sleep(max(0.0, slow["t0"] + (k + 2) / slow["fps"] - time.perf_counter()))
                n = k + 2
            else:
                n = int((time.perf_counter() - slow["t0"]) * 1000)
            body = json.dumps({"sessionid": sid, "n": n}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

        def handle(self):
            try:
                super().handle()
            except OSError:
                pass  # the recorder closed a connection: expected

    slowServer = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowGame)
    threading.Thread(target=slowServer.serve_forever, daemon=True).start()

    def run_slow(fps, seconds, dropAfter=None):
        """Capture from the slow fake game: (result, frame numbers written, seconds taken, slot)."""
        slow.update(fps=fps, up=True)
        A.stopEvent.clear()
        A.lastMatchEnd.clear()
        A.matchList.matches, A.matchList.updated = {sid: {"game_status": "playing"}}, time.time()
        slot = A.Slot(0, "echovrTEST.exe")
        slot.port = slowServer.server_address[1]
        slot.crash_reason = lambda: None
        slot.screen_error = lambda: None
        slot.game_logs = lambda: []
        t = A.Track(sid)
        state, r = slot.get_session()

        def driver():
            if dropAfter is not None:
                time.sleep(dropAfter)
                slow["up"] = False
                return
            time.sleep(seconds)
            A.stopEvent.set()
        threading.Thread(target=driver, daemon=True).start()
        path = os.path.join(SCRATCH, "capture_slow.raw")
        began = time.time()
        with open(path, "wb") as f:
            result = A.capture(slot, t, r, f)
        took = time.time() - began
        A.stopEvent.clear()
        with open(path, "rb") as f:
            ns = [json.loads(line.split(b"\t", 1)[1])["n"] for line in f if line.strip()]
        return result, ns, took, slot

    result, ns, took, slot = run_slow(32.0, 4)
    check("read-ahead: a 32 fps game is captured at about 30 frames/s (16 with one request at a time)",
          27 <= len(ns) / took <= 31, f"{len(ns) / took:.1f}/s")
    check("read-ahead: frames in order and none written twice", ns == sorted(set(ns)), f"{len(ns)} frames, {len(set(ns))} different")
    check("read-ahead: its connections are closed when the capture ends", slot.pipe == [] and slot.pipePending is None)
    result, ns, took, slot = run_slow(0, 3)
    check("read-ahead: not used for a fast game (30 frames/s as before)", 28 <= len(ns) / took <= 31 and not slot.pipeLogged,
          f"{len(ns) / took:.1f}/s")
    result, ns, took, slot = run_slow(60.0, 4)
    check("read-ahead: a 60 fps game still gives about 30 frames/s, in order, no repeats",
          27 <= len(ns) / took <= 31 and ns == sorted(set(ns)), f"{len(ns) / took:.1f}/s")
    result, ns, took, slot = run_slow(13.2, 4)
    check("read-ahead: a 13 fps game gives about 13 frames/s (6.6 with one request at a time)",
          11 <= len(ns) / took <= 14 and ns == sorted(set(ns)), f"{len(ns) / took:.1f}/s")
    result, ns, took, slot = run_slow(32.0, 30, dropAfter=1.5)
    check("read-ahead: API drops mid-capture -> 'stalled' after API_DOWN_GRACE as before, earlier frames kept",
          result[:2] == ("interrupted", "stalled") and 5.5 <= took <= 10 and len(ns) > 25 and ns == sorted(set(ns)),
          f"{result[:2]} after {took:.1f}s, {len(ns)} frames")
    slowServer.shutdown()

    def raw_capture(session, stamp="2026-11-06 12:00:00", count=200, append=False):
        folder = os.path.join(A.WORK_DIR, session)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"{session}.echoreplay")
        with open(path, "ab" if append else "wb") as f:
            if append:
                f.write(A.NEWLINE)
            for i in range(count):
                f.write(f'{stamp}.{i:06d}\t{{"sessionid":"{session}","n":{i},"map_name":"mpl_combat_test"}}'.encode() + A.NEWLINE)
        return path

    def zip_frames(path, session, stamp, count):
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(f"{session}.echoreplay", "".join(f'{stamp}.{i:06d}\t{{"sessionid":"{session}","n":{i}}}\r\n' for i in range(count)))

    def frames_in(zipPath):
        frames = {}
        A.read_replay_frames(zipPath, frames)
        with zipfile.ZipFile(zipPath) as z:
            blank = sum(1 for line in z.read(z.namelist()[0]).split(A.NEWLINE)[:-1] if not line.strip())
        return frames, blank

    def saved(session):
        return glob.glob(os.path.join(A.REPLAY_ROOT, "other", f"*{session}.echoreplay"))

    A.REPLAY_COMPRESSION = "deflate"
    good = "AAAAAAAA-0000-0000-0000-000000000001"
    raw = raw_capture(good)
    size = os.path.getsize(raw)
    A.save_replay_safe(good, "", "2026-11-06 12-00-00")
    files = saved(good)
    check("a good save writes the replay and removes the raw capture", len(files) == 1 and not os.path.exists(raw), str(files))
    with zipfile.ZipFile(files[0]) as z:
        check("the saved replay is intact and complete", z.testzip() is None and z.infolist()[0].file_size == size)

    bad = "AAAAAAAA-0000-0000-0000-000000000002"
    raw = raw_capture(bad)
    real = A.verify_zip

    def corrupt_then_verify(path, name, rawPath):
        with open(path, "r+b") as f:  # damage the compressed data, as a bad write would
            f.seek(60)
            f.write(b"\xff" * 40)
        real(path, name, rawPath)
    A.verify_zip = corrupt_then_verify
    failedBefore = A.STATS["save_failed"]
    A.save_replay_safe(bad, "", "2026-11-06 12-00-01")
    A.verify_zip = real
    check("a bad zip is never published", not saved(bad))
    check("a bad zip keeps the raw capture for the next start", os.path.isfile(raw))
    check("a bad zip counts as a failed save", A.STATS["save_failed"] == failedBefore + 1)
    A.save_replay_safe(bad, "", "2026-11-06 12-00-01")
    check("the kept raw capture saves on the retry", len(saved(bad)) == 1 and not os.path.exists(raw))

    # --- a stop + start mid match must end in ONE replay with every frame (2026-11-09: 49F3A4DC lost 3542 frames) ---
    split = "AAAAAAAA-0000-0000-0000-000000000003"
    raw = raw_capture(split)
    A.save_replay_safe(split, "", "2026-11-06 12-00-00", keepRaw=True)
    check("stopped mid match: a replay is saved AND the raw capture is kept for the resume", len(saved(split)) == 1 and os.path.isfile(raw))
    raw_capture(split, stamp="2026-11-06 12:00:05", count=100, append=True)  # resumed after the restart
    A.save_replay_safe(split, "", "2026-11-06 12-00-00")
    files = saved(split)
    frames, blank = frames_in(files[0]) if files else ({}, 0)
    check("the resumed capture ends in one replay file, raw capture removed", len(files) == 1 and not os.path.exists(raw), str(files))
    check("that file has every frame of both parts, none twice", len(frames) == 300, str(len(frames)))
    check("the gap between the parts is marked with a blank line", blank == 1, str(blank))
    earlier = os.path.join(A.REPLAY_ROOT, "other", f"[2026-11-06 11-59-00] {split}.echoreplay")  # an older save under another name
    zip_frames(earlier, split, "2026-11-06 11:59:00", 50)
    raw_capture(split, stamp="2026-11-06 12:01:00")  # relaunched into the same match later
    A.save_replay_safe(split, "", "2026-11-06 12-01-00")
    files = saved(split)
    frames, blank = frames_in(files[0]) if files else ({}, 0)
    check("every replay file of a match is combined into one", len(files) == 1 and len(frames) == 550, f"{files} {len(frames)}")
    check("the combined file is named after its first frame", files and os.path.basename(files[0]).startswith("[2026-11-06 11-59-00]"), str(files))
    check("all three gaps are marked", blank == 3, str(blank))
    # the [11-59-00] file had the combined file's own name and is replaced by it (a verified superset); the other is moved
    retired = glob.glob(os.path.join(A.REPLAY_ROOT, A.MERGED_PARTS_DIR, "*", f"*{split}*.echoreplay"))
    check("superseded files are moved to _merged_parts, never deleted", len(retired) == 1 and "12-00-00" in retired[0], str(retired))
    # --- maintenance: matches an older version left split are combined ---
    import ecranked_paths
    s4 = "AAAAAAAA-0000-0000-0000-000000000004"
    zip_frames(os.path.join(A.REPLAY_ROOT, "other", f"[2026-11-06 13-00-00] {s4}.echoreplay"), s4, "2026-11-06 13:00:00", 60)
    zip_frames(os.path.join(A.REPLAY_ROOT, "other", f"[2026-11-06 13-05-00] {s4}.echoreplay"), s4, "2026-11-06 13:05:00", 40)
    s5 = "AAAAAAAA-0000-0000-0000-000000000005"  # two copies of one capture (old folders have those): not a split match
    zip_frames(os.path.join(A.REPLAY_ROOT, "other", f"[2026-11-06 14-00-00] {s5}.echoreplay"), s5, "2026-11-06 14:00:00", 60)
    zip_frames(os.path.join(A.REPLAY_ROOT, "other", f"[2026-11-06 14-00-01] {s5}.echoreplay"), s5, "2026-11-06 14:00:00", 60)
    ecranked_paths.IDLE_SECONDS, idle = 0, ecranked_paths.IDLE_SECONDS
    try:
        n = A.combine_split_replays([s4, s5], log=lambda *_: None, rebuild_reports=False)
    finally:
        ecranked_paths.IDLE_SECONDS = idle
    files = saved(s4)
    check("maintenance combines a split match into one file", n[0] == 1 and len(files) == 1 and len(frames_in(files[0])[0]) == 100, f"{n} {files}")
    check("maintenance leaves plain copies of one capture alone", len(saved(s5)) == 2)
    n = A.combine_split_replays([s5], log=lambda *_: None, rebuild_reports=False, force=True)
    check("the Combine button (force) also combines plain copies, without doubling frames", n[0] == 1 and len(saved(s5)) == 1 and len(frames_in(saved(s5)[0])[0]) == 60, f"{n} {saved(s5)}")
    os.makedirs(os.path.join(A.WORK_DIR, s4), exist_ok=True)  # being recorded right now
    zip_frames(os.path.join(A.REPLAY_ROOT, "other", f"[2026-11-06 13-09-00] {s4}.echoreplay"), s4, "2026-11-06 13:09:00", 10)
    n = A.combine_split_replays([s4], log=lambda *_: None, rebuild_reports=False, force=True)
    check("even forced, a match being recorded is never touched", n == (0, 1) and len(saved(s4)) == 2, f"{n} {saved(s4)}")
    shutil.rmtree(os.path.join(A.WORK_DIR, s4), ignore_errors=True)
    check("the dispatcher knows when it is idle", A.Dispatcher([]).idle())


def main():
    quick = "--quick" in sys.argv
    only = None  # --only b,h  runs just those layers
    if "--only" in sys.argv:
        only = set(sys.argv[sys.argv.index("--only") + 1].lower().replace(",", ""))
    t0 = time.time()
    try:
        layers = (layer_a, layer_b, layer_c) + (() if quick else (layer_d,)) + (layer_e, layer_f, layer_g, layer_h)
        for fn in layers:
            if only is not None and fn.__name__[-1] not in only:
                continue
            try:
                fn()
            except Exception as e:  # a crashing test is a finding too
                import traceback
                check(f"{fn.__name__} ran to the end", False, traceback.format_exc()[-600:])
    finally:
        shutil.rmtree(SCRATCH, ignore_errors=True)
    print(f"\n=== {R['PASS']} passed, {R['WARN']} warnings, {R['FAIL']} failed  ({time.time() - t0:.0f} s)")
    for status, name, detail in FAILS:
        print(f"  {status}: {name}\n         {detail[:400]}")
    sys.exit(1 if R["FAIL"] else 0)


if __name__ == "__main__":
    main()
