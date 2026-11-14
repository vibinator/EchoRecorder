"""Report the new combat stats from combat frames of a match. Takes a raw capture or a saved .echoreplay.
python -I new_stats.py <path>   Reads only; the capture may still be open."""
import json
import sys
import zipfile

NEW = ["best_elimination_streak", "healing", "healing_received", "teammate_healing", "stuns", "stuns_received", "scans",
       "scans_received", "suicides", "self_damage", "current_elimination_streak", "elimination_death_ratio", "solo_kills",
       "headshot_kills"]
path = sys.argv[1]
if zipfile.is_zipfile(path):
    with zipfile.ZipFile(path) as z:
        lines = z.read(z.namelist()[0]).splitlines()
else:
    lines = open(path, "rb").read().splitlines()
frames = with_players = with_new = 0
peak = {k: 0 for k in NEW}
last = {}
for line in lines:
    body = line.partition(b"\t")[2]
    if not body.strip():
        continue
    try:
        d = json.loads(body)
    except ValueError:
        continue
    frames += 1
    players = [p for t in d.get("teams", [])[:2] for p in t.get("players", [])]
    if players:
        with_players += 1
    for p in players:
        s = p.get("stats") or {}
        if any(k in s for k in NEW):
            with_new += 1
        last[(p.get("userid"), p.get("name"))] = s
        for k in NEW:
            v = s.get(k)
            if isinstance(v, (int, float)):
                peak[k] = max(peak[k], v)
print(f"frames {frames}, with players {with_players}, player samples carrying new keys {with_new}")
print("peak across all players:")
for k in NEW:
    print(f"  {k:30s} {peak[k]}")
print("last stats per player:")
for (uid, name), s in last.items():
    print(f"  {name}: kills={s.get('kills')} deaths={s.get('deaths')} damage={s.get('damage')} "
          + " ".join(f"{k}={s[k]}" for k in NEW if s.get(k)))
