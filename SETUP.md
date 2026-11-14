# Setting up EchoRecorder from this repo

How to get the recorder running again on a new or wiped PC, starting from nothing but this GitHub repo.
The full description of the program is in [README.md](README.md).

## What the repo holds, and what it doesn't

**In the repo (everything needed to rebuild the program):**

| Folder | What it is |
|---|---|
| `app\` | The recorder (`APICapture.py`, `APICaptureGUI.py`), the spectator camera (`camera_director.py`, `map_geometry.py`, `map_free.py`), the OBS/Twitch service (`combat_stream_service.py`), the build scripts, the tests |
| `app\plugins\` | The three game plugin DLLs, already built: `EchoCombatSessionStats.dll`, `EchoEventLog.dll`, `SkipIntro.dll` |
| `app\camera_project\` | What `export_camera_project.py` wraps around the camera to make the camera-only program |
| `plugin_source\` | C++ source and build scripts for the three DLLs (where each came from: `combat_api_stats_dll\UPSTREAM.md`, `skip_intro\README.md`) |
| `third_party\` | Detours (for the DLLs), the echo-symbols name tables, the map models the camera's wall data is built from |
| `docs\` | Data formats, schemas, and the reference tables the build copies into the data folder |
| `reverse_engineering\` | How the game addresses were found (needed again when the game updates) |

**Not in the repo:**

- `build\`, `dist\`, `rollback\` - build output, the running program, old builds. All rebuilt by the steps below.
- Your settings (`dist\APICapture.settings.json`): camera boxes, OBS password, Twitch key. Enter them again in the window.
- Your recorded data in the data folder (`E:\ECRanked\Replays`, `matches`, `combat_stats`, `events`, `eventlogs`, `discoveries`). Back that up separately if you want to keep it.
- The game itself.
- The original `logdir.h` that SkipIntro was written with. A stand-in is in `plugin_source\skip_intro\` (see its README).

## 1. Install the tools

1. **Python 3.15, 64-bit**, from python.org, with "tcl/tk and IDLE" (tkinter) and "Add python.exe to PATH" ticked.
   (The program runs on 3.9+, but the versions in `requirements.txt` were tested with 3.15.)
2. **Git** and the **GitHub CLI** (`gh`). Portable copies work too: there's no need to install them system-wide.
3. Sign in to GitHub, since the repo is private: `gh auth login`.

## 2. Get the code

```powershell
cd E:\ECRanked
gh repo clone vibinator/EchoRecorder
cd EchoRecorder
python -m pip install -r requirements.txt
```

The folder can be anywhere. `E:\ECRanked\EchoRecorder` is just where it was.

If the folder is on a network share, git refuses to work in it ("dubious ownership"). Run git with `-c safe.directory=*`, or once: `git config --global --add safe.directory "*"`.

## 3. Run it from source (no build needed)

```powershell
python app\APICaptureGUI.py
```

`--start` begins recording at once. The plugin DLLs are already in `app\plugins\`, where the program looks for them.

## 4. Build the .exe

```powershell
python app\build_exe.py
```

This writes `dist\APICaptureGUI.py` (one file holding all the modules, DLLs and tables) and then
`dist\APICaptureGUI.exe` (about 22 MB, with its own Python: the PC that runs it needs nothing installed).
It takes a minute or two.

**Check the build:**

```powershell
dist\APICaptureGUI.exe --selftest
type dist\selftest.txt
```

A good build lists the three DLLs, and on the last line `director loaded, walls for 4 map(s), 84 fixed cameras`.
The `echovr build` line reports on the game install: it says `could not read ...` if the game isn't installed or isn't at the expected path.

## 5. The game and the data folder

- **The game** is expected at `C:\Program Files\Meta Horizon\Software\Software\pc-latest\ready-at-dawn-echo-arena\bin\win10\echovr.exe`
  (`GAME_DIR` in `app\APICapture.py`). The plugins only work with the one exact game build they were made for (see README, "Changing for a new game version").
- **The data folder** is `E:\ECRanked` by default. To use another one, set the environment variable `ECRANKED_DIR`. If drive `E:` doesn't exist, the program uses its own folder. The subfolders are created on first use.
  The build also copies the reference tables into `<data folder>\reference` from `docs\` and `third_party\`.

## 6. Optional

- **Tests:** `python app\camera_test.py --quick` (camera, a few seconds; without `--quick` it also plays four saved replays from the data folder, about 3 minutes) and `python app\e2e_test.py --quick` (the whole recorder; it checks your real data too, so on an empty PC expect warnings for missing data).
- **Rebuild the plugin DLLs.** You only need to if you change their source: the built DLLs are in `app\plugins\`. Install Visual Studio 2022 Build Tools with the C++ workload, then run:
  - `plugin_source\build_event_log.bat` for `EchoEventLog.dll`
  - `plugin_source\build_session_stats.bat` for `EchoCombatSessionStats.dll` (or build it the upstream way: `plugin_source\combat_api_stats_dll\UPSTREAM.md`)
  - `plugin_source\build_skip_intro.bat` for `SkipIntro.dll`

  Each copies its DLL into `app\plugins\`; then build the .exe again. The last two scripts haven't been run yet: there were no C++ tools on the PC they were written on.
- **Rebuild the map data** (`map_geometry.py`, `map_free.py`): `python app\build_map_geometry.py` and `python app\build_map_free.py`. These need saved replays in `<data folder>\Replays`.
- **The camera-only program:** `python app\export_camera_project.py` writes `EchoCombat-Spectator-Camera` beside this folder. Its own GitHub repo is `vibinator/EchoCombat-Spectator-Camera` (private).
- **Updating a running recorder:** drop a new build next to it as `dist\APICaptureGUI.update.exe`. It installs itself between matches (see README, "Updating the running recorder").
