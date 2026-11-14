# ECRanked data formats - read this before parsing any file

Everything the recorder produces is plain **UTF-8 JSON** (one document per file) or **CSV**. Each JSON file starts with
`"format"` and `"schema_version"`. A JSON Schema for each is in this folder, so you can validate a file before you trust it.

| File | Schema | Made by |
|---|---|---|
| `E:\ECRanked\matches\<MatchID>.json` | `match.schema.json` | match_report.py |
| `E:\ECRanked\events\<MatchID>.json` | `events.schema.json` | decode_events.py |
| `E:\ECRanked\combat_stats\<MatchID>\<name>.json` | `player_stats.schema.json` | APICapture |
| `E:\ECRanked\discoveries\discoveries.json` (+ `.log`) | `discoveries.schema.json` | discoveries.py |
| `E:\ECRanked\Replays\<map>\[time] <MatchID>.echoreplay` | (zip of JSON lines, see below) | APICapture |
| `E:\ECRanked\eventlogs\events-<pid>.jsonl[.gz]` | (raw, see below) | EchoEventLog.dll |
| `E:\ECRanked\reference\*.csv` | (see CSV section) | build_reference.py |

(`E:\ECRanked` is the default data root. Set the `ECRANKED_DIR` environment variable to move it; on a PC without an `E:`
drive the application's own folder is used.)

## The 9 rules that prevent wrong results

1. **64-bit ids are TEXT.** `userid` and `shot_id` are written as strings (`"1253331851049959565"`). They are bigger than
   9,007,199,254,740,991, the largest integer JavaScript (and any parser that uses doubles) can hold, so a number would be
   silently rounded to a wrong value. Keep them as strings, or parse into int64 / BigInt. Never into float/double.
2. **Join players on `userid`, never on name or `playerid`.** Names change and can repeat (two players can both be
   "Furo"). `playerid` is a slot number (1-10) that exists only inside one match: it is re-used when someone leaves, and
   one account can hold several slots. `events` records carry both so you can see which slot did what.
3. **Match id = file name = `session_id` / `session` / `sessionid` inside = replay name = `combat_stats` folder.** It is the
   36-character uuid (compare case-insensitively).
4. **Times have no time zone.** Strings like `2026-11-04T17:41:47` are the **local clock of the PC that recorded** (no `Z`,
   no offset). `t` in events is Unix seconds counted on that same local clock (so it is *not* UTC). Do not convert it as if it
   were UTC. If you must compare across PCs, record their time zone yourself.
5. **Ignore fields you do not know.** New fields appear when the game or the tools gain features. `schema_version` only goes
   up when a field is removed or changes meaning. Stats objects can also gain new numeric keys.
6. **`null` is not 0.** `players[].events` is `null` when the match has no event log (unknown). `userid` in an event is
   `null` if the player could not be found near that moment. A slot field (`killer`, `stunner`, ...) is `null` when the
   game named nobody (slot 65535: stunned or killed by the map); files from before 2026-11-09 hold `65535` there instead.
7. **Spectators are never in these files.** The third team of `/session` (the observers, including the recorder's own account)
   is excluded; only a count (`spectators_excluded`) is kept.
8. **Check `events_complete` before using event counts.** In a match report it is `true` / `false` / `null`. `false` means the
   raw event log ended early (the game wrote the rest nowhere); shots, kills_by_weapon etc. are then too low. `stats` come from the
   replay and are always complete. The events file has the details in `coverage`.
9. **`damage_taken` and `damage_taken_raw` are always 0** in these captures: the game does not give them to spectators. Treat
   0 as "not available", not as "took no damage". The same goes for the stats added on 2026-11-06, which read 0 for all 9 players
   in the first match tested (`85E83C46`): `best_elimination_streak`, `healing`, `healing_received`, `teammate_healing`, `stuns`,
   `stuns_received`, `scans`, `scans_received`, `suicides`, `self_damage`, `current_elimination_streak`,
   `elimination_death_ratio`, `solo_kills`, `headshot_kills`. Older files lack them. For stuns and self-kills use the `events`
   block of the match report, not these fields.

## Meaning of the numbers

* **kills** - kills of other players as the game counts them; self-kills are not included. **deaths** includes self-kills.
  So the sum of kills and the number of `kill` events can differ by exactly the self-kills (`events.self_kills`).
* **eliminations** - a separate game counter, usually larger than kills.
* **damage / objective_damage** - game damage units (decimals). **objective_time** - seconds. Objective fields apply to payload
  maps; **hill_captures / hill_defends** only to point-capture modes (0 otherwise).
* A player's stats are the **sum over their slots** in the match. If a slot is taken over by another player while it still
  shows the previous occupant's totals, the previous totals are subtracted. Stats are sampled from every 3rd replay frame.
* `combat_stats/.../*.json` values are **increments** (`"op": "add"`), the same shape the stats uploader uses: add `val` to
  a running total. They are not lifetime totals.
* `combat_stats/.../*.json` files are from **public Echo Combat matches**, recorded as `"mode": "echo_combat"` and
  `"lobby_type": "public"`. Older files lack these two fields.
* Counts such as kills can appear as `3` or `3.0`: treat the same.
* Floats in the match report are rounded to 3 decimals.
* A recorder restart mid match saves several replays of one match. Reports built since 2026-11-06 use all of them and then also
  have `replay_parts` (paths, oldest first) and `capture_gaps_s` (seconds without capture between parts); `events_complete` is
  `false` if a gap is over 90 s. `current_elimination_streak` and `elimination_death_ratio` appear only in replay frames.
  Since 2026-11-09 the recorder **combines** the parts into one replay file at save time (and once at start-up for matches that
  were already split): one file named after its first frame, frames in time order, a blank line at each gap; the superseded
  files are moved to `Replays\_merged_parts\<map>\`, never deleted. `replay_parts` therefore only appears for matches whose
  parts could not be combined; `capture_gaps_s` appears whenever the capture has a gap of over 5 s (between parts or inside
  one file), and `events_complete` is `false` when a gap is over 90 s. An event that falls inside a gap is still labelled
  with a player when the same account held that slot in the frames on both sides of the gap (gaps up to 5 minutes).
* **`outcome`** (reports since 2026-11-09): the match result as the replay shows it. On round-based maps (dyson, combustion)
  `blue_rounds` / `orange_rounds` are the final round score, `blue_points` / `orange_points` the last round's progress (100 =
  won), `winner` the team with more rounds (only when it has at least 2; otherwise `null`) and `round_changes` lists every
  round boundary. On payload maps (gauss, fission) the round score stays 0-0 and `winner` is `null`: use `payload_pushes`
  (one entry per push: when it started and ended, `max_checkpoint`, `max_distance`) and `final_timers`. Older reports lack
  the block; rebuild them with `python match_report.py --rebuild`.
* **`awards`** (events files and match reports since 2026-11-09): the game's own end-of-match awards, decoded from the
  `R15NetTopAwardsMsg` message the game sends once when the scoreboard appears. Each entry names the award, the stat it is
  based on, the winner's value, slot, team, name and `userid`. 16 awards are known: `mvp` (score), `assassin` (kills),
  `cannoneer` (damage), `super_star` (eliminations), `hot_shot` (best elimination streak), `sniper` (headshot kills),
  `renegade` (solo kills), `specialist` (assists), `shock_trooper` (stuns), `medic` (healing), `tank` (damage absorbed),
  `guard` (objective time), `defender` (objective eliminations), `controller` (objective damage), `infiltrator` (hill
  captures), `immovable_object` (hill defends). A match gets `mvp` plus up to 3 more cards. There are **no thresholds**:
  the winner is simply the top player of that stat (310 of 317 checks against the replay; winners with a value of 1 occur),
  and which 3 categories are shown looks like a weighted random pick among the categories whose top value is above 0
  (in 167 full-card matches: guard 56 %, specialist 23 %, defender 21 %, assassin and cannoneer 14 %, controller 6 %,
  super_star 1 %; the lead over the second-placed player makes no difference). Fewer cards appear when fewer categories
  have a value, and a match that ended empty has none. In the match report each player also has `awards` (list of award names, `[]` =
  none); both are `null` when the events file predates this field. Rebuild with `python decode_events.py --rebuild-all`
  then `python match_report.py --rebuild`.
* **`derived`** per player (since 2026-11-09): `kd` = kills / max(deaths, 1), `kills_per_min`, `damage_per_min` (null when
  present under 30 s). Pure arithmetic on `stats` and `present_seconds`, provided so readers do not each do it differently.

## Names and hex values

* Weapons, tacmods, ordnance and maps are the game's **lower-case symbol names** (`rifle`, `smg`, `scout_aoe`, `det`,
  `heal`, `mpl_combat_gauss`). The game's hash ignores case, so capitalisation is unknown.
* A name that is not known yet is written as the raw hash `0x` + 16 lower-case hex digits (for example
  `0x0f642a34f8d049ab`). Look it up in `reference\data\hash_lookup.json` (203,717 names, from github.com/Dualgame/echo-symbols,
  CC0) or with the "Hex lookup" window. `weapon_hex` in a kill event always holds the raw value.
* Hex strings are always lower-case, `0x`-prefixed, 16 digits for 64-bit symbols.
* Coordinates are `[x, y, z]` in the game's world units, the same system as the replay's `head.position`, `rhand.pos` etc.
* `weapon_value` in shot events is a per-weapon number whose meaning is **unconfirmed**; do not build on it.
* Shot events use the weapon the player held in the nearest replay frame; right at a weapon swap it can be the wrong one.

## Replays (`.echoreplay`)

A **ZIP** archive holding one text file `<MatchID>.echoreplay`. Each line is `<local timestamp><TAB><one /session JSON
document>`. A blank line marks a gap where the game was relaunched. The JSON is the game's own `/session` output, saved
unchanged (so any new game field is preserved). Read it with a streaming parser: a match is about 10,000-17,000 lines.
`teams[0]` = blue, `teams[1]` = orange, `teams[2]` = spectators (ignore). Player `userid` there is a JSON **number**
(the game's own output): parse it as int64 / string, not double.

## Raw event logs (`eventlogs\events-<pid>.jsonl[.gz]`)

A log is plain text while its game may be writing it. The recorder later gzips it to `events-<pid>.jsonl.gz` and removes
the plain file, once the game is gone and the file has been idle for 10 minutes. Process ids get re-used, so one `.gz` can
hold several logs one after another (and a plain file can exist beside it: that one is the newest); `t` restarts in each.
Read `.gz` files with any gzip reader that handles multiple parts (Python's `gzip` does).

JSON lines, one network message each: `{"t": ms-since-the-game-started, "sym": "0x<message hash>", "name": "<message name
or empty>", "peer": n, "size": bytes, "hex": "<first bytes of the payload, little-endian>"}`. `<pid>` is the game process;
`APICapture.log` has lines `Event log: process <pid> -> match <MatchID>`. The decoded form is `events\<MatchID>.json`.
Payload layouts are in `reference\message_layouts.csv`.

## CSV files in `reference\`

Header row, UTF-8, comma separated, quotes as needed. `weapon_symbols.csv`: symbol, name, status.
`message_types.csv`: symbol, name, status (`confirmed-runtime` seen live / `derived` computed from the name / `unknown`),
times_seen, payload_sizes, first_payload_hex. `functions.csv` / `memory_layout.csv` / `message_layouts.csv` /
`hex_values.csv` / `unknown_values.csv`: see their header rows; every row has a `status` saying how sure it is.
Treat anything not `verified` / `confirmed-*` as a hint.

## Validating a file (Python)

```python
import json
from jsonschema import Draft202012Validator          # pip install jsonschema
schema = json.load(open(r"E:\ECRanked\reference\formats\match.schema.json", encoding="utf-8"))
Draft202012Validator(schema).validate(json.load(open(r"E:\ECRanked\matches\<MatchID>.json", encoding="utf-8")))
```

JavaScript: read `userid` / `shot_id` as strings, they are already strings in these files, so `JSON.parse` is safe. Do not
use `Number(...)` on them. (The raw `.echoreplay` lines are the exception: use a BigInt-aware parser there.)

## Versions

`schema_version` 1 = this document. Files written by older tool versions are upgraded in place by `upgrade_formats.py`
(it runs at every start of the application): it adds `format` / `schema_version` and turns numeric ids into strings.
