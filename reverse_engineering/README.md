# Reverse engineering notes (echovr.exe 34.4.631547.1)

SHA-256 of the analysed binary: `b6d08277e5846900c81004b64b298df6acba834b69700a640b758bda94a52043`
(`bin\win10\echovr.exe`, 35,397,120 bytes, PE timestamp `0x6452dff6`, image base `0x140000000`).

## Reproducing the analysis

1. Copy `echovr.exe` to a work folder. Install **JDK 25+** and **Ghidra 12.x**.
2. Import and analyse (about 10-15 minutes; needs a large heap or it runs out of memory):
   `set GHIDRA_HEADLESS_MAXMEM=12G` then
   `analyzeHeadless <projdir> echovr -import echovr.exe -overwrite`
   (`launch.properties` is **not** read by the headless launcher; only `GHIDRA_HEADLESS_MAXMEM` is.)
3. Run the scripts in `ghidra_scripts/` against the project, e.g.
   `analyzeHeadless <projdir> echovr -process echovr.exe -noanalysis -scriptPath ghidra_scripts -postScript DecompileAt.java out.txt 140f80860`

| Script | Use |
|---|---|
| `DecompileAt.java <out> <addr>...` | decompiled C of the function at each address, plus its callers and callees |
| `FindStrings.java <out> <regex>` | defined strings matching a regex, with the functions that use them |
| `HashedNames.java <out> <fn>` | the string literals passed to the name-hash function (= the message names) |
| `DumpTables.java <out>` | the two 256-entry lookup tables of the name hash |
| `ListFuncs.java <out> <from> <to>` | functions in an address range with caller / callee counts |

## How the key addresses were found (RVAs; add `0x140000000` for the VA)

| Address | Role | Found by |
|---|---|---|
| `0xd264c0` | kill-ticker callback for `R15NetDamageablePlayerKilled` | combat_api's notes; confirmed by decompiling it |
| `0xd19ed0` | registers that callback: `FUN_140107f80("R15NetDamageablePlayerKilled")` then `FUN_140f80ed0(registry, symbol, ...)` | callers of the callback |
| `0xf80ed0` | subscribe(registry, message symbol, priority, handler) - 192 callers | seen in the registration above |
| `0xf80860` | **dispatcher**: looks up all handlers of a message symbol and calls them; logs "[NETDATA]: Receive %s (%llu bytes) from Peer" | neighbouring functions of the subscribe code; it reads the same registry offsets (`+0x5e0`, `+0x5f8`, `+0x640`, `+0x648`) |
| `0x107f80` / `0x107fd0` / `0x1080b0` | name hash / table mix / byte shuffle | called with the message-name strings; reimplemented in `tools/echohash.py` |
| `0x15c290` | combat `/session` serializer (hooked by combat_api) | combat_api RE-EVIDENCE |

Message symbol = `mix(0x6d451003fb4b172e, name_hash(name))` (tables in `evidence/tables.txt`). The reimplementation reproduces
all 306 symbols the game itself computed (`symbols.csv` written by the logger). **Weapon / ordnance symbols use a different
hash (CSymbol64 - see `tools/csymbol64.py`, from github.com/Dualgame/echo-symbols)**; with it all 15 combat_api weapon values
are reproduced.

## Payload layouts

Decoded from the live logs and verified against replays (see `docs/reference_snapshot/message_layouts.csv`, one row per
field with how sure it is). `tools/explore.py <message-name-fragment>` prints, for every 4-byte offset of a message, how
many distinct values it takes and what they look like as ints / floats - the method used to find fields. Timestamps
of events are aligned to the replay by matching `PlayerKilled` events with `last_kill` changes (20 of 20 within 0.01 s).

## Evidence folder

`evidence/decompiled/out1-4.txt` are the decompiled functions the conclusions rest on; `strings1.txt` lists the 960 `R15Net*`
strings in the binary; `names.txt` the 186 names passed to the hash function; `tables.txt` the hash tables; `funcs1.txt` the
function list around the registry code.

## Diagnostic

`tools/inject_test.py <port> <dll>...` starts a game (no match) with DLLs injected by queued `LoadLibraryW` APCs - used to
prove that this injection works for both plugins.

## Not done / open

Ordnance throws as separate events, exact per-hit damage and the meaning of `weapon_value` in `GameFireGun` (+0x30).
`R15NetReliableStatUpdate` carries the game's own stat JSON; only 8 stats are ever sent.

## Stats not sent to spectators

`EchoCombatSessionStats.dll` also reads these records since 2026-11-06. Offsets and int/real kinds come from the arguments in the
stat setup code at RVA `0x148900`-`0x148c84` (`tools/disasm_range.py`, `tools/scan_stat_strings.py`).

| Offset | Record | JSON key | Kind | Possible source for later collection |
|---|---|---|---|---|
| `0x730` | CombatBestEliminationStreak | `best_elimination_streak` | int | kill and respawn events (define when a streak ends) |
| `0x760` | CombatHealing | `healing` | real | `R15NetDamageableHealthBroadcast` (unproven) |
| `0x790` | CombatHealingReceived | `healing_received` | real | `R15NetDamageableHealthBroadcast` (unproven) |
| `0x7c0` | CombatTeammateHealing | `teammate_healing` | real | none found |
| `0x7f0` | CombatStuns | `stuns` | int | stun events (`stuns_given`) |
| `0x820` | CombatStunsReceived | `stuns_received` | int | stun events |
| `0x850` | CombatScans | `scans` | int | `R15NetSensorPing` (unproven) |
| `0x880` | CombatScansReceived | `scans_received` | int | `R15NetSensorPing` (unproven) |
| `0x8b0` | CombatSuicides | `suicides` | int | kill events (`self_kills`) |
| `0x8e0` | CombatSelfDamage | `self_damage` | real | `R15NetDamageableHealthBroadcast` (unproven) |
| `0x910` | CombatCurrentEliminationStreak | `current_elimination_streak` | int | replay frames only |
| `0x940` | CombatEliminationDeathRatio | `elimination_death_ratio` | real | can be computed from eliminations and deaths |
| `0x970` | CombatSoloKills | `solo_kills` | int | none found |
| `0x9a0` | CombatHeadshotKills | `headshot_kills` | int | none found |

First real test (match `85E83C46`, 11,315 frames, whole match): all 14 read 0 for all 9 players while kills, deaths
and damage advanced. The likely reason is that the server only sends spectators the 8 stats above. Treat 0 in these fields as
"not available". `tools/new_stats.py <capture or replay>` prints the peak of each field.
