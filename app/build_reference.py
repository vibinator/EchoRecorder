"""Builds reference/*.csv and reference/HEX_REFERENCE.md: every hex value collected from Echo VR, in separate files
for quick lookup. Re-run any time:   python build_reference.py

  reference/hex_values.csv      everything in one table (category, name, hex, meaning, status, source)
  reference/functions.csv       code addresses (RVAs) in echovr.exe
  reference/memory_layout.csv   structure offsets
  reference/weapon_symbols.csv  kill-weapon symbols (last_kill.killed_with), named and unknown
  reference/message_layouts.csv decoded payload fields of the event messages
  reference/message_types.csv   network message names -> symbol, with what the event logs saw of each
  reference/unknown_values.csv  what is NOT known yet
  reference/HEX_REFERENCE.md    the same, readable

Status values: confirmed-runtime (seen in a live game), confirmed-disassembly (read from echovr.exe), combat_api-docs
(from the combat_api repo), derived (computed by us, checked against confirmed values), unknown.
"""
import csv
import glob
import json
import os
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ecranked_paths  # noqa: E402

OUT = ecranked_paths.subdir("reference")  # <data root>/reference
EVENT_LOGS = [os.path.join(folder, "events-*" + ext)  # finished logs are compressed
              for folder in (ecranked_paths.subdir("eventlogs"), os.path.join(os.environ.get("LOCALAPPDATA", ""), "EchoEventLog"))
              for ext in (".jsonl", ".jsonl.gz")]
NAMES_FILE = os.path.join(HERE, "..", "reverse_engineering", "tools", "names.txt")
sys.path.insert(0, os.path.join(HERE, "..", "reverse_engineering", "tools"))  # echohash.py

BUILD = "echovr.exe 34.4.631547.1"

# (name, hex, meaning, status, source)
GAME = [
    ("PE TimeDateStamp", "0x6452dff6", "identifies the supported echovr.exe build", "confirmed-runtime", "PE header of this PC's echovr.exe"),
    ("SizeOfImage", "0x2231000", "image size of the supported build", "confirmed-runtime", "PE header"),
    ("Image base", "0x140000000", "preferred load address (RVA + this = VA)", "confirmed-disassembly", "Ghidra"),
    ("SHA-256", "0xb6d08277e5846900c81004b64b298df6acba834b69700a640b758bda94a52043", "hash of echovr.exe 34.4.631547.1", "confirmed-runtime", "computed on this PC; matches combat_api RE-EVIDENCE"),
    ("Message seed", "0x6d451003fb4b172e", "mixed with name_hash(name) to give a network message symbol", "confirmed-disassembly", "FUN_140d19ed0; reproduces 45/45 game symbols"),
    ("Hash start value", "0x8040201008040201", "initial value of name_hash (empty string)", "confirmed-disassembly", "FUN_140107f80"),
    ("Hash table 1 (VA)", "0x1416cf920", "256 qwords, used by mix()", "confirmed-disassembly", "FUN_140107fd0"),
    ("Hash table 2 (VA)", "0x1416d0120", "256 qwords, indexed by character", "confirmed-disassembly", "FUN_140107f80"),
    ("Kill message symbol slot (VA)", "0x14209fc08", "cached symbol of R15NetDamageablePlayerKilled", "confirmed-disassembly", "FUN_140d19ed0"),
]
FUNCTIONS = [  # name, rva, signature / meaning, status, source
    ("Combat /session serializer", "0x15c290", "void(request*, Json*) - hooked by combat_api to add stats", "combat_api-docs", "RE-EVIDENCE"),
    ("Arena /session serializer", "0x155c80", "range 0x155c80..0x157916", "combat_api-docs", "RE-EVIDENCE"),
    ("Shared session metadata", "0x1b2ebb", "range 0x1b2ebb..0x1b3767", "combat_api-docs", "RE-EVIDENCE"),
    ("/session listener + routes", "0x1b869f", "range 0x1b869f..0x1b91c6; routes /session /camera_transform /camera_mode /ui_visibility /nameplates_visibility /minimap_visibility /enemy_team_muted /team_muted /player_bones", "combat_api-docs", "RE-EVIDENCE"),
    ("Kill ticker PlayerKilled callback", "0xd264c0", "void(kill_ticker*, const message*) - hooked by combat_api", "combat_api-docs", "RE-EVIDENCE; confirmed in our disassembly"),
    ("Kill ticker OnEnabledAfterComponents", "0xd19ed0", "registers 0xd264c0 for R15NetDamageablePlayerKilled", "confirmed-disassembly", "Ghidra"),
    ("Player name helper", "0x1c98c0", "const char*(net*, uint16 entrant)", "combat_api-docs", "RE-EVIDENCE"),
    ("JSON int setter", "0x5fd4f0", "void(Json*, path, int64)", "combat_api-docs", "RE-EVIDENCE"),
    ("JSON float setter", "0x5fdb10", "void(Json*, path, float)", "combat_api-docs", "RE-EVIDENCE"),
    ("JSON string setter", "0x5fdb30", "void(Json*, path, const char*)", "combat_api-docs", "RE-EVIDENCE"),
    ("Network message dispatcher", "0xf80860", "void(registry, symbol, ?, peer, payload, size) - hooked by EchoEventLog; calls every handler of a message", "confirmed-runtime", "Ghidra + event log (469k messages)"),
    ("Message handler subscribe", "0xf80ed0", "ushort(registry, symbol, priority, handler*, flag) - 192 callers", "confirmed-disassembly", "Ghidra"),
    ("name_hash(const char*)", "0x107f80", "game's 64-bit name hash (recursive)", "confirmed-runtime", "reimplemented, 45/45 match"),
    ("hash mix(a, b)", "0x107fd0", "table lookups + shuffle", "confirmed-runtime", "reimplemented, 45/45 match"),
    ("hash shuffle", "0x1080b0", "8-way byte shuffle used by mix()", "confirmed-disassembly", "Ghidra"),
    ("Pack-and-send helper (unverified)", "0xf81110", "stores a queued message in a pool (5 callers)", "unknown", "Ghidra, not analysed"),
]
LAYOUT = [  # structure, offset, meaning, status, source
    ("request", "+0x18", "net-state pointer", "combat_api-docs", "RE-EVIDENCE"),
    ("net-state", "+0xdc", "mapping extent", "combat_api-docs", "RE-EVIDENCE"),
    ("net-state", "+0xe2", "entrant count (uint16)", "combat_api-docs", "RE-EVIDENCE"),
    ("net-state", "+0x138", "handle table (4-byte entries)", "combat_api-docs", "RE-EVIDENCE"),
    ("net-state", "+0x178", "entrant array", "combat_api-docs", "RE-EVIDENCE"),
    ("entrant", "stride 0x250", "size of one entrant; packed word: team=(p>>10)&7, handle=p&0x1f", "combat_api-docs", "RE-EVIDENCE"),
    ("net-state", "+0x7098 + slot*0x4d08", "per-slot match-stat block base", "combat_api-docs", "RE-EVIDENCE"),
    ("stat record (48 B)", "+0x1c / +0x20 / +0x24", "accumulation control / value / sample count", "combat_api-docs", "RE-EVIDENCE"),
    ("stat slot", "+0x580", "CombatKills (int)", "combat_api-docs", "RE-EVIDENCE"),
    ("stat slot", "+0x5b0", "CombatAssists (int)", "combat_api-docs", "RE-EVIDENCE"),
    ("stat slot", "+0x5e0", "CombatDeaths (int)", "combat_api-docs", "RE-EVIDENCE"),
    ("stat slot", "+0x610", "CombatDamage (float)", "combat_api-docs", "RE-EVIDENCE"),
    ("stat slot", "+0x640", "CombatDamageTaken -> damage_taken_raw (float, does not advance)", "combat_api-docs", "RE-EVIDENCE"),
    ("stat slot", "+0x670", "CombatEliminations (int)", "combat_api-docs", "RE-EVIDENCE"),
    ("stat slot", "+0x6a0", "CombatObjectiveEliminations (int)", "combat_api-docs", "RE-EVIDENCE"),
    ("stat slot", "+0x6d0", "CombatObjectiveTime (float)", "combat_api-docs", "RE-EVIDENCE"),
    ("stat slot", "+0x700", "CombatObjectiveDamage (float)", "combat_api-docs", "RE-EVIDENCE"),
    ("stat slot", "+0x9d0", "CombatDamageAbsorbed -> damage_taken (float; 0 for every player in our captures)", "combat_api-docs", "RE-EVIDENCE"),
    ("stat slot", "+0xa00", "CombatHillCaptures (int)", "combat_api-docs", "RE-EVIDENCE"),
    ("stat slot", "+0xa30", "CombatHillDefends (int)", "combat_api-docs", "RE-EVIDENCE"),
    ("kill message", "+0x10 -> payload", "pointer to the kill payload", "combat_api-docs", "RE-EVIDENCE"),
    ("kill payload", "+0x14 / +0x10 / +0x08", "killer id (u32) / killed id (u32) / weapon symbol (u64)", "combat_api-docs", "RE-EVIDENCE"),
    ("dispatcher registry", "+0x5e0 / +0x5f8 / +0x640 / +0x648", "handler hash table buckets / pages / page size / handler pool (stride 0x30)", "confirmed-disassembly", "Ghidra 0xf80860"),
    ("handler entry (0x30)", "+0x28 callback, +0x10 context, +0x18 argument block", "what the dispatcher calls: callback(context, &args, payload, size, ?, peer)", "confirmed-disassembly", "Ghidra 0xf80860"),
]
WEAPONS = {  # symbol -> name (combat_api's table)
    0x2fc487904a734284: "shotgun", 0x2fd09d9a5075538f: "grenade", 0x2fd5839e4d605298: "blaster", 0x2fd69c8c5f615b9e: "assault",
    0x41d2d5321928020a: "rocket", 0x5b370a0a8f236fe0: "r15_ord_burst", 0x5b370a0c883e72f1: "r15_ord_drone",
    0xa2ca32a57a66308c: "r15_ord_stun", 0xc8c33e4829670bbe: "stun", 0xc8e8d0b1a894e7fe: "det",
    0xd5ebbf55f4b0e0b6: "r15_ord_dot", 0xd5ebbf55f4b0eab6: "r15_ord_det", 0xd5ebbf55f4b5fda1: "r15_ord_arc",
    0xd5ebbf55f4b8e0a1: "r15_ord_loc", 0xe32dc7c9da8051a4: "scout",
}
# Symbols seen in last_kill.killed_with that have no name (value -> note)
COMBAT_API_WEAPONS = set(WEAPONS)
UNKNOWN_WEAPONS = {}
# Names found through github.com/Dualgame/echo-symbols (CC0): their CSymbol64 reproduces all 15 combat_api weapon hashes.
for _h, _n in ((0xe32dc7c8d08948b5, "rifle"), (0x41d2ca3c1d2d1213, "magnum"), (0x0f642a34f8d049ab, "blaster_cone"),
               (0xc8e8d0b1a883efed, "smg"), (0x03827748e8bedae7, "scout_aoe"), (0x110f59bd67eba78d, "rocket_aoe")):
    WEAPONS[_h] = _n
HASH_SCHEME = ("CSymbol64: h=0xffffffffffffffff; per byte c (A-Z folded to a-z): h=(h<<8)^T[h>>56]^c; T[i]=clmul(0x95ac9329ac4bc9b5, 2*i). "
               "Network message symbols are different: mix(0x6d451003fb4b172e, name_hash(name)).")
UNEXPOSED_STATS = ["CombatBestEliminationStreak", "CombatHealing", "CombatHealingReceived", "CombatTeammateHealing",
                   "CombatStuns", "CombatStunsReceived", "CombatScans", "CombatScansReceived", "CombatSuicides",
                   "CombatSelfDamage", "CombatSoloKills", "CombatHeadshotKills"]


LAYOUTS = [  # message, offset, type, meaning, status
    ("R15NetDamageablePlayerKilled", "+0x00", "u32", "event object id (same for every kill in a match: 0x1dc28e)", "partly decoded"),
    ("R15NetDamageablePlayerKilled", "+0x04", "f32", "constant 1.2", "partly decoded"),
    ("R15NetDamageablePlayerKilled", "+0x08", "u64", "weapon symbol (CSymbol64)", "verified: 20/20 kills vs replay"),
    ("R15NetDamageablePlayerKilled", "+0x10", "u32", "killed playerid", "verified: 20/20"),
    ("R15NetDamageablePlayerKilled", "+0x14", "u32", "killer playerid", "verified: 20/20"),
    ("R15NetGameFireGun", "+0x00", "u32", "gun instance id (differs per player and weapon)", "observed"),
    ("R15NetGameFireGun", "+0x04..+0x10", "4xf32", "unit quaternion (muzzle orientation)", "probable"),
    ("R15NetGameFireGun", "+0x14..+0x1c", "3xf32", "muzzle position (within 1.0 of the shooter's hand in 1281/1282 shots)", "verified"),
    ("R15NetGameFireGun", "+0x20", "f32", "always 1.0", "observed"),
    ("R15NetGameFireGun", "+0x24..+0x2c", "3xf32", "aim point (end of the shot ray)", "probable"),
    ("R15NetGameFireGun", "+0x30", "f32", "per-weapon value: rifle 11, assault 9, smg 6, magnum 50, scout ~55-60 (falls with range), rocket 30, blaster 2, chain 7", "observed; meaning unconfirmed (damage per bullet?)"),
    ("R15NetGameFireGun", "+0x34", "u32", "shooter playerid", "verified: 1282/1282"),
    ("R15NetGameFireGun", "+0x38", "u64", "shot id (unique per shot)", "observed"),
    ("R15NetAbilityActivate", "+0x00", "u32", "playerid", "verified"),
    ("R15NetAbilityActivate", "+0x04", "u32", "1 = tacmod switched on, 0 = switched off", "verified"),
    ("R15NetAbilityCooldown", "+0x00", "u32", "playerid (sent when the tacmod cooldown starts)", "probable"),
    ("R15NetGameActivateHealBubbleMsg", "+0x10", "u32", "playerid who used the heal bubble", "probable"),
    ("R15StunPlayerMsg", "+0x00", "u32", "stunned playerid", "verified: stunner carried the stun ordnance (2/2)"),
    ("R15StunPlayerMsg", "+0x04", "u32", "stunner playerid", "verified (2/2)"),
    ("R15StunPlayerMsg", "+0x08", "f32", "stun duration in seconds (1.75 in all 4 seen)", "observed"),
    ("R15NetReliableStatUpdate", "+0x00", "u32", "player index (1..10 = playerid); then a NUL-terminated JSON text", "observed"),
    ("R15NetReliableStatUpdate", "+0x04..", "json", "the game's own stat update, e.g. {\"CombatKills\":{\"op\":\"add\",\"val\":1}}; only 8 stats ever sent: CombatDamage, Eliminations, ObjectiveDamage, Assists, Deaths, Kills, ObjectiveTime, ObjectiveEliminations", "verified from 1,529 messages"),
    ("R15NetExplosionPlayerDamage", "+0x10..+0x18", "3xf32", "position (explosion / hit point)", "probable"),
    ("R15NetExplosionPlayerDamage", "+0x20", "u32", "0x09d534f0 + n for the hit player (n = index), 0xffffffff when none", "observed"),
    ("R15ForcePushPlayer", "+0x00..+0x08", "3xf32", "push direction (unit vector)", "probable"),
    ("R15NetCooldownActive / R15NetCooldownRefund", "+0x00", "u32", "0x09d534f0 + n (n = 0..7, likely a player or slot index)", "observed"),
    ("R15NetDamageableDealDamage", "+0x14", "f32", "decreasing number (410.5, 406, 376 ...): looks like an objective's health", "observed; unconfirmed"),
]


def write_csv(name, header, rows):
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, name), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def message_stats():
    """Per message symbol: count, sizes, first payload sample - from the EchoEventLog files."""
    stats = {}
    for path in [p for pattern in EVENT_LOGS for p in glob.glob(pattern)]:
        with ecranked_paths.open_event_log(path) as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("name") == ecranked_paths.CLOCK_LINE_NAME:
                    continue
                s = stats.setdefault(d["sym"], {"name": d["name"], "count": 0, "sizes": set(), "sample": d["hex"][:96]})
                s["count"] += 1
                if len(s["sizes"]) < 6:
                    s["sizes"].add(d["size"])
                if d["name"] and not s["name"]:
                    s["name"] = d["name"]
    return stats


def main():
    import echohash as H
    seen = message_stats()
    names = []
    if os.path.isfile(NAMES_FILE):
        for line in open(NAMES_FILE, encoding="utf-8", errors="replace"):
            n = line.strip()
            if not n.isprintable() or not n.isascii():
                continue
            i = n.find("R15")
            names.append(n[i:] if i > 0 else n)  # drop stray leading characters from the string table
    computed = {}
    for n in sorted(set(names)):
        computed[f"0x{H.message_symbol(n):016x}"] = n

    # message_types.csv: every symbol we know a name for, plus every symbol seen in a log
    rows = []
    for sym in sorted(set(computed) | set(seen)):
        s = seen.get(sym)
        name = (s or {}).get("name") or computed.get(sym, "")
        status = "confirmed-runtime" if (s and s["name"]) else ("derived" if sym in computed and not s else "unknown")
        rows.append((sym, name, status, s["count"] if s else 0,
                     ";".join(str(x) for x in sorted(s["sizes"])) if s else "", s["sample"] if s else ""))
    write_csv("message_types.csv", ["symbol", "name", "status", "times_seen", "payload_sizes", "first_payload_hex"], rows)
    unnamed_seen = [r for r in rows if r[2] == "unknown"]

    # weapon_symbols.csv
    wrows = [(f"0x{k:016x}", v, "combat_api-docs" if k in COMBAT_API_WEAPONS else "echo-symbols (hash reproduces the 15 known)") for k, v in sorted(WEAPONS.items(), key=lambda kv: kv[1])]
    wrows += [(f"0x{k:016x}", "(name unknown)", "unknown: " + note) for k, note in UNKNOWN_WEAPONS.items()]
    write_csv("weapon_symbols.csv", ["symbol", "name", "status"], wrows)

    write_csv("message_layouts.csv", ["message", "offset", "type", "meaning", "status"], LAYOUTS)
    write_csv("functions.csv", ["name", "rva", "meaning", "status", "source"], FUNCTIONS)
    write_csv("memory_layout.csv", ["structure", "offset", "meaning", "status", "source"], LAYOUT)

    unknown = [("weapon symbol", f"0x{k:016x}", note) for k, note in UNKNOWN_WEAPONS.items()]
    unknown += [("stat record offset", "-", f"{n}: tracked by the game, offset not read yet") for n in UNEXPOSED_STATS]
    decoded = {l[0].split(" / ")[0] for l in LAYOUTS if "verified" in l[4]}
    unknown += [("message payload layout", r[0], f"{r[1] or '(unnamed)'}: field layout not decoded (sizes {r[4]})")
                for r in rows if r[3] and r[1] not in decoded]
    unknown += [("message name", r[0], f"seen {r[3]}x, no name known (sizes {r[4]})") for r in unnamed_seen]
    unknown += [("field", "-", "damage_taken / damage_taken_raw read 0 for every player (spectator games)")]
    unknown += [("field", "-", "tacmod / ordnance activation: which message and payload field carries the tacmod or ordnance id")]
    unknown += [("field", "-", "stun events: R15NetPunchableStunNode is a script node; the network message for a stun is not identified")]
    write_csv("unknown_values.csv", ["kind", "hex", "what is missing"], unknown)

    allrows = [("game", n, h, m, s, src) for n, h, m, s, src in GAME]
    allrows += [("function", n, h, m, s, src) for n, h, m, s, src in FUNCTIONS]
    allrows += [("layout", f"{a} {b}", b, c, d, e) for a, b, c, d, e in LAYOUT]
    allrows += [("weapon", n, h, "kill weapon symbol", s, "combat_api") for h, n, s in wrows]
    allrows += [("message", n, h, f"seen {c}x", s, "event log / derived") for h, n, s, c, _, _ in rows]
    write_csv("hex_values.csv", ["category", "name", "hex", "meaning", "status", "source"], allrows)

    # markdown
    def table(title, header, data):
        out = [f"\n## {title}\n", "| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
        out += ["| " + " | ".join(str(c).replace("|", "/") for c in r) + " |" for r in data]
        return "\n".join(out)

    md = [f"# Echo VR hex reference ({BUILD})", "",
          "Generated by build_reference.py. Separate lookup files are in this folder (CSV).",
          f"Named message symbols: {sum(1 for r in rows if r[1])}; seen in event logs: {sum(1 for r in rows if r[3])}; unnamed seen: {len(unnamed_seen)}."]
    md.append(table("Game / hash constants", ["name", "hex", "meaning", "status", "source"], GAME))
    md.append(table("Functions (RVAs in echovr.exe)", ["name", "rva", "meaning", "status", "source"], FUNCTIONS))
    md.append(table("Memory layout", ["structure", "offset", "meaning", "status", "source"], LAYOUT))
    md.append("\n## Hash schemes\n\n" + HASH_SCHEME)
    md.append(table("Kill weapon symbols", ["symbol", "name", "status"], wrows))
    md.append(table("Decoded message layouts", ["message", "offset", "type", "meaning", "status"], LAYOUTS))
    md.append(table("Seen in event logs (by volume)", ["symbol", "name", "status", "seen", "sizes"],
                    [(r[0], r[1] or "(unnamed)", r[2], r[3], r[4]) for r in sorted(rows, key=lambda r: -r[3]) if r[3]]))
    md.append(table("NOT known yet", ["kind", "hex", "what is missing"], [u for u in unknown if u[0] != "message payload layout"]))
    with open(os.path.join(OUT, "HEX_REFERENCE.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")
    print(f"wrote {OUT}: {len(allrows)} values, {len(rows)} message symbols ({sum(1 for r in rows if r[3])} seen), "
          f"{len(wrows)} weapon symbols, {len(unknown)} unknown items")


if __name__ == "__main__":
    main()
