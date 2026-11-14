"""Flags anything NEW that shows up in a match so it cannot get lost: a stat, a player or /session field, a weapon /
tacmod / ordnance / map name, a kill-weapon hash, or a network message type, with a saved sample of each.

    python discoveries.py                     scan every replay (first run = baseline: everything seen so far is known)
    python discoveries.py <SessionID>         scan one match

Registry: reference/discoveries.json   {category: {value: {first_seen, match, count, sample, baseline}}}
New items are also appended to reference/discoveries.log (one line each) and returned to the caller (the recorder
writes them into APICapture.log as "NEW ..." lines). Nothing is ever dropped silently: replays keep every raw
/session field, raw network messages stay in %LOCALAPPDATA%\\EchoEventLog, and the registry records what is new.
"""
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

_DIR = ecranked_paths.subdir("discoveries", legacy=os.path.join(HERE, "reference"), pattern="discoveries.*")
REGISTRY = os.path.join(_DIR, "discoveries.json")
LOG = os.path.join(_DIR, "discoveries.log")
EVENT_LOGS = [os.path.join(folder, "events-*" + ext)  # new and old location; finished logs are compressed
              for folder in (ecranked_paths.subdir("eventlogs"), os.path.join(os.environ.get("LOCALAPPDATA", ""), "EchoEventLog"))
              for ext in (".jsonl", ".jsonl.gz")]
SAMPLE_EVERY = 20  # frames
LOADOUT_FIELDS = ("Weapon", "TacMod", "Ordnance", "Arm")


def _paths(obj, prefix="", depth=0):
    """Key paths of a /session frame, e.g. 'payload.checkpoint'. Lists are entered once (teams[].players[].stats.kills)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{prefix}.{k}" if prefix else k
            yield path, v
            if depth < 6:
                yield from _paths(v, path, depth + 1)
    elif isinstance(obj, list) and obj and isinstance(obj[0], (dict, list)):
        yield from _paths(obj[0], prefix + "[]", depth + 1)
        for extra in obj[1:6]:  # other entries can have other fields (e.g. a player with a rare field)
            if isinstance(extra, dict):
                yield from _paths(extra, prefix + "[]", depth + 1)


def load():
    try:
        with open(REGISTRY, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save(reg):
    reg["_format"] = {"format": "ecranked.discoveries", "schema_version": 1}
    os.makedirs(os.path.dirname(REGISTRY), exist_ok=True)
    tmp = REGISTRY + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(reg, f, indent=1, sort_keys=True)
    os.replace(tmp, REGISTRY)


def collect_replay(replay_path):
    """{category: {value: sample}} from a sample of the replay's frames."""
    found = {k: {} for k in ("session_fields", "map", "loadout", "kill_weapon")}
    with zipfile.ZipFile(replay_path) as z:
        with z.open(z.namelist()[0]) as fh:
            for n, line in enumerate(fh):
                if n % SAMPLE_EVERY:
                    continue
                body = line.partition(b"\t")[2]
                if not body.strip():
                    continue
                try:
                    d = json.loads(body)
                except ValueError:
                    continue
                for path, value in _paths(d):
                    if path not in found["session_fields"]:
                        found["session_fields"][path] = repr(value)[:80]
                if d.get("map_name"):
                    found["map"].setdefault(d["map_name"], "")
                lk = d.get("last_kill") or {}
                if lk.get("killed_with"):
                    found["kill_weapon"].setdefault(lk["killed_with"], f"{lk.get('killer')} -> {lk.get('killed')}")
                for tm in d.get("teams", []):
                    for p in tm.get("players", []):
                        for field in LOADOUT_FIELDS:
                            if p.get(field):
                                found["loadout"].setdefault(f"{field}={p[field]}", "")
    return found


def collect_events(session, event_files):
    """Message types in the raw event logs of this match: {symbol: sample}. Named or not."""
    found = {}
    for path in event_files:
        with ecranked_paths.open_event_log(path) as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("name") == ecranked_paths.CLOCK_LINE_NAME:
                    continue
                key = f"{d['sym']} {d['name'] or '(unnamed)'}"
                if key not in found:
                    found[key] = f"size {d['size']}: {d['hex'][:96]}"
    return found


def scan(session, replay_path, event_files=(), log=None, baseline=None):
    """Compare a match against the registry; returns the list of new items (and records them).
    baseline=True records everything as already known (used when seeding from existing matches)."""
    reg = load()
    if baseline is None:
        baseline = reg is None
    reg = reg or {}
    now = datetime.datetime.now().isoformat(timespec="seconds")
    found = collect_replay(replay_path)
    if event_files:
        found["message_type"] = collect_events(session, event_files)
    new = []
    for category, items in found.items():
        known = reg.setdefault(category, {})
        for value, sample in items.items():
            if value in known:
                known[value]["count"] += 1
                continue
            known[value] = {"first_seen": now, "match": session, "count": 1, "sample": sample, "baseline": baseline}
            if not baseline:
                new.append((category, value, sample))
    save(reg)
    if new:
        with open(LOG, "a", encoding="utf-8") as f:
            for category, value, sample in new:
                f.write(f"{now}\t{session}\t{category}\t{value}\t{sample}\n")
        for category, value, sample in new:
            (log or print)(f"NEW {category}: {value}  [{sample}]  (match {session})")
    return new


def find_replay(session):
    for p in glob.glob(r"E:\ECRanked\Replays\*\*" + session + "*.echoreplay"):
        return p
    return None


def main():
    args = sys.argv[1:]
    sessions = []
    if args:
        sessions = [re.search(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f-]{27}", a).group(0) for a in args]
    else:
        sessions = [os.path.basename(p)[:-5] for p in sorted(glob.glob(os.path.join(ecranked_paths.subdir("matches"), "*.json")))]
    seeding = load() is None  # first run: everything in the existing matches is baseline, not new
    for session in sessions:
        replay = find_replay(session)
        if replay:
            new = scan(session, replay, baseline=seeding or None)
            print(f"{session}: {len(new)} new")
    if seeding:  # the message types in the event logs recorded so far are known too
        reg = load() or {}
        known = reg.setdefault("message_type", {})
        now = datetime.datetime.now().isoformat(timespec="seconds")
        for path in [p for pattern in EVENT_LOGS for p in glob.glob(pattern)]:
            for key, sample in collect_events("", [path]).items():
                known.setdefault(key, {"first_seen": now, "match": "", "count": 1, "sample": sample, "baseline": True})
        save(reg)
        print(f"seeded {len(known)} message types")


if __name__ == "__main__":
    main()
