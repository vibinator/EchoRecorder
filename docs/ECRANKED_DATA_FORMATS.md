# ECRanked recorder data - where to find the format documentation

The recorder writes these folders here: `Replays`, `matches`, `events`, `combat_stats`, `discoveries`, `eventlogs`, `reference`.

**Read first:** `reference\formats\FORMATS.md` (rules for parsing; 64-bit ids are text, times have no time zone, join on userid).
**Schemas:** `reference\formats\match.schema.json`, `events.schema.json`, `player_stats.schema.json`, `discoveries.schema.json`.
**Look up any hex value or name:** `reference\` (CSV tables) and `reference\data\hash_lookup.json` (203,717 names).
