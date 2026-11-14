# Where this comes from

EchoCombatSessionStats.dll adds combat match stats and a last-kill object to the game's local `/session` API.

- **Upstream:** https://github.com/Dualgame/combat_api (MIT, by Dualgame), commit `3ceefaf` of 2026-08-01. Its `src/` holds these files.
- **Changed here:** `combat_session_stats_core.h` adds 14 stats the upstream version leaves out (best/current elimination streak, healing, healing received, teammate healing, stuns, stuns received, scans, scans received, suicides, self damage, elimination/death ratio, solo kills, headshot kills), and a `team_total` flag so streaks and ratios are given per player only. `combat_session_stats.cpp`, `EchoCombatSessionStats.def` and `LICENSE` are the same as upstream.

## Building it

Either of these needs Visual Studio 2022 Build Tools with the C++ workload.

1. **Simple:** `..\build_session_stats.bat` compiles these files with `cl` against `third_party\detours` and copies the DLL to `app\plugins\`. It was written on 2026-11-14 and hasn't been run yet.
2. **The upstream way** (the one its authors validated): clone Dualgame/combat_api, copy the three files from this folder over its `src\`, and follow its `docs/BUILD.md` (MSBuild, with Detours 4.0.1 from NuGet). Copy `EchoCombatSessionStats.dll` into `app\plugins\`.

Either way, check that the DLL exports ordinal 1 `DetoursExportPlaceholder` and imports only `KERNEL32.dll`, as the shipped one does.
