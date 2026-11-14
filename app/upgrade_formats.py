"""Brings JSON files written by older versions up to the current format (safe to run repeatedly).

    python upgrade_formats.py         only files that are new or changed since the last run
    python upgrade_formats.py --all   every file (e.g. after moving replays, so their saved paths get repaired)

Changes: adds "format" / "schema_version" to every file, and writes the 64-bit ids (userid, shot_id) as text strings,
because JavaScript and some JSON libraries round numbers above 9,007,199,254,740,991 and would silently corrupt them.
See reference/formats/FORMATS.md.

<data root>/upgrade_formats.state.json remembers each finished file's modified time and size, so the next run can skip
it without reading it. Files with something still to repair (see _unresolved) are looked at again on every run.
"""
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ecranked_paths  # noqa: E402

STATE_FILE = "upgrade_formats.state.json"
UPGRADE_VERSION = 1  # raise when an upgrade_* function changes, so that every file is checked again
_unresolved = set()  # paths the upgrade_* functions could not fully repair yet: never remembered as finished


def text_id(value):
    return None if value is None else str(value)


def write(path, data, indent=None):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=indent)
    os.replace(tmp, path)


def upgrade_match(path):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    before = json.dumps(d, sort_keys=True)
    for p in d.get("players", []):
        p["userid"] = text_id(p.get("userid"))
    # paths written before the data moved to the data root point at folders that no longer exist
    sid = d.get("session_id", "")
    events = os.path.join(ecranked_paths.data_root(), "events", sid + ".json")
    if d.get("events_file") and not os.path.isfile(d["events_file"]):
        d["events_file"] = events if os.path.isfile(events) else None
    if d.get("replay") and not os.path.isfile(d["replay"]):
        found = glob.glob(os.path.join(ecranked_paths.data_root(), "Replays", "*", "*" + sid + "*.echoreplay"))
        if found:
            d["replay"] = found[0]
        else:
            _unresolved.add(path)
    d = {"format": "ecranked.match", "schema_version": 1, **{k: v for k, v in d.items() if k not in ("format", "schema_version")}}
    if json.dumps(d, sort_keys=True) != before:
        write(path, d, indent=1)
        return True
    return False


def upgrade_events(path):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    before = json.dumps(d, sort_keys=True)
    for e in d.get("events", []):
        for key in list(e):
            if key == "userid" or key.endswith("_userid") or key == "shot_id":
                e[key] = text_id(e[key])
    d = {"format": "ecranked.events", "schema_version": 1, **{k: v for k, v in d.items() if k not in ("format", "schema_version")}}
    d.setdefault("other_messages", {})  # older files did not keep samples of undecoded messages
    if json.dumps(d, sort_keys=True) != before:
        write(path, d)
        return True
    return False


def upgrade_player_stats(path):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    before = json.dumps(d, sort_keys=True)
    d["userid"] = text_id(d.get("userid"))
    if d["userid"] is None and d.get("sessionid"):  # written by an older version: take it from the match report
        try:
            report = json.load(open(os.path.join(ecranked_paths.data_root(), "matches", d["sessionid"] + ".json"), encoding="utf-8"))
            ids = {p["userid"] for p in report["players"] if d.get("displayname") in p["names_used"]}
            if len(ids) == 1:
                d["userid"] = ids.pop()
        except (OSError, ValueError, KeyError):
            pass
        if d["userid"] is None:  # the match report may not exist yet
            _unresolved.add(path)
    ordered = {"format": "ecranked.player_stats", "schema_version": 1, "displayname": d.get("displayname"), "userid": d["userid"],
               "sessionid": d.get("sessionid")}
    ordered.update({k: v for k, v in d.items() if k not in ordered})
    if json.dumps(ordered, sort_keys=True) != before:
        write(path, ordered)
        return True
    return False


def signature(path):
    info = os.stat(path)
    return [info.st_mtime_ns, info.st_size]


def load_finished(state_path):
    """{path relative to the data root: signature} from the last run; empty if missing, unreadable or from another version."""
    try:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
        return state["files"] if state["version"] == UPGRADE_VERSION else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def main(check_all=False):
    root = ecranked_paths.data_root()
    state_path = os.path.join(root, STATE_FILE)
    previous = {} if check_all else load_finished(state_path)
    finished = {}  # rebuilt each run, so deleted files drop out
    counts = {"matches": 0, "events": 0, "combat_stats": 0}
    skipped = 0
    failed = []
    _unresolved.clear()
    for name, upgrade, pattern in (("matches", upgrade_match, ("matches", "*.json")),
                                   ("events", upgrade_events, ("events", "*.json")),
                                   ("combat_stats", upgrade_player_stats, ("combat_stats", "*", "*.json"))):
        for path in glob.glob(os.path.join(root, *pattern)):
            key = os.path.relpath(path, root)
            try:  # one bad file (e.g. still being written by the recorder) must not stop the rest
                sig = signature(path)  # taken before reading: a write during the upgrade makes the next run look again
                if previous.get(key) == sig:
                    finished[key] = sig
                    skipped += 1
                    continue
                changed = upgrade(path)
                counts[name] += changed
                if path not in _unresolved:
                    finished[key] = signature(path) if changed else sig
            except Exception as e:
                failed.append(f"{key}: {type(e).__name__}: {e}")
    write(state_path, {"version": UPGRADE_VERSION, "files": finished})
    print("upgraded:", counts, "unchanged, skipped:", skipped)
    if failed:
        raise RuntimeError(f"{len(failed)} file(s) not upgraded, will try again next run. First: {failed[0]}")


if __name__ == "__main__":
    main(check_all="--all" in sys.argv)
