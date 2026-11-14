# Echo Combat spectator camera

Directs the camera of an Echo VR spectator game in Echo Combat matches, through the game's own HTTP API. It replaces
the game's built-in spectator camera, which cuts every few seconds, often shows nobody, and stays in the empty map
when a match ends.

```
python spectator_camera.py                  # the game on this PC, API on port 6721
python spectator_camera.py --port 6722      # the game was started with -httpport 6722
python spectator_camera.py --replay FILE    # no game: run over a saved .echoreplay and list what it would show
```

Python 3.9 or newer, nothing else to install (run on 3.9.13 and 3.15.2). The game must be a spectator
(`echovr.exe -spectatorstream`) with API access switched on (`"EnableAPIAccess": true` in `settings_mp_v2.json`).
Stop it with Ctrl+C: the game is left in its own follow view (the game never takes its camera back by itself).

**What it needs to run: `spectator_camera.py`, `camera_director.py`, `map_geometry.py` and `map_free.py` in one
folder, and nothing else** - no replay files, no data folder, no files of the recorder's. The map data (walls, the
game's fixed cameras, where players have been) is inside `map_geometry.py` and `map_free.py`. Saved replays are used
only by the tests' whole-match checks (skipped when there are none), `live_test.py` (which plays one as the game),
`camera_sim.py` and the `build_` scripts that remake the map data.

This is the camera of the ECRanked recorder, which records and streams public Echo Combat matches. The code here is
generated from the recorder's (`export_camera_project.py` there), so it is the same camera; this project runs it for
one game without recording anything.

## What it shows

* **During play: the action.** Every living player gets a score for what it is doing (enemies in a clear line, aim,
  damage dealt, a kill just made, being on the payload or the capture point). Every view that could be shown is
  weighed by the scores of the players that would be in its picture, and the best is held 8-25 s (a killer 3 s longer,
  a player just killed 1.2 s). Two kinds of view:
  * the **view of a player, from behind it**: a camera 3-6 m behind the way the player faces, up to 60 degrees to
    either side, a little above, at a place players' heads have been in many saved matches (`map_free.py`: half-metre
    cubes visited in 20 of the 28,000 replays it was made from; a line of sight must pass through cubes visited in 8,
    and show no wall by the map models). Of those places it prefers the ones whose picture holds more of the other
    players who are fighting, and it aims part of the way from what its player aims at to the middle of that fight.
    It stays where it is while that is nearly as good as the best place (a head looking about does not swing it),
    flies to a better one in a straight line through such cubes - the line to its player swinging round no faster
    than 60 degrees a second, so its player stays in the picture - and cuts when there is no such line or the new
    place is more than 120 degrees round its player.
  * where no such place is known, the **trail view**: a camera on the path that player has just flown - where a
    player's head has just been is certainly open space inside the map. It behaves like an operator on a leash: it
    starts 2.5-6 m back, at the place from which it looks most the way the player looks, then stands still and only
    turns while the player is within 6 m with a clear line. It follows along the path when the player gets further
    away, comes nearer when a wall is on the line, and backs away the way the player came when the player comes too
    near. It aims at what the player is looking at or shooting at, as far as the player stays well inside the
    picture.
  * one of the **game's own fixed cameras** (the places the game's camera stood still in 80 old replays per map,
    with the direction their makers pointed them): when it has a clear line to three or more players of both teams
    and holds about as much of the action as the best trail view - or shows a crowd: four or more players of both
    teams close together, fighting. It stays up to 20 s on a crowd.
* **War rooms.** Before a match and between rounds everybody is in the two war rooms, 250 m outside the map. A camera
  of its own stands still there, 5-14 m from the middle of one room's players and a little above them, at a place
  players have been, turned and zoomed to hold them; it shows one room for 12 s, then the other, and moves within a
  room only when it no longer holds most of its players. Where it finds no such place it gives the camera to the
  game's follow view, which slides about behind one player.
* **Celebration room.** When the match is over: the players in front of the scoreboard for 6 s, then the scores close
  up, with the game's overlay switched off (on payload maps the "TEAM WINNER" banner would cover the board).

Each part can be switched off: `--camera room` (only the celebration room), `--no-room`, `--no-behind` (the trail
view only), `--no-fixed`, `--no-war-rooms`, `--no-war-own` (the game's follow view in the war rooms), or a file
`spectator_camera.settings.json` next to the program with any of `{"camera": "director" | "room" | "game",
"camera_room": true, "camera_behind": true, "camera_fixed": true, "camera_war_rooms": true, "camera_war_own": true}`.
That file is read again every 5 seconds, so `{"camera": "game"}` makes it let go in the middle of a match.

## How well it does

Measured by running it over saved matches frame by frame and comparing what its camera would have shown with what
the game's own camera showed in the same match (`camera_sim.py`). On the two fullest matches of each map (8 matches,
9-10 players, 506 kills):

| | game's camera | this camera |
|---|---|---|
| kills with the killer or the victim in the picture | 74 % | 85 % |
| kills with both in the picture | 49 % | 64 % |
| a cut | every 11-17 s, a tenth of its shots under half a second | every 8 s, median shot 6-8 s |

The game's camera is judged more generously there (anybody within 50 degrees of the middle of its picture counts),
and whether a wall is in the way is a guess from the map models for both. That table is of the trail view alone
(2026-11-12). With the view from behind the player (2026-11-13), over 32 saved matches in the recorder's own
simulation: the camera is behind its player (within 60 degrees of the way it faces) 83 % of the time where the trail
view was 57 %, in front of it 7 % where it was 25 %; kills with the killer or the victim in the picture 90 %, both
72 %; of the players who are fighting, 62 % are in the picture; a cut every 6.8 s; nobody in the picture for 0.4 s
or more about once in ten minutes. On the strips of pictures of its first live match the recorder's owner marked 35
of 39 as right. These are numbers from saved matches, not a judgement of the picture: see "Limits".

## How the camera is set

The game's API on its `-httpport` (6721 unless given):

* `POST /camera_mode {"mode": "api"}` hands the camera over; `POST /camera_transform {px, py, pz, qx, qy, qz, qw, fovy}`
  places it. `fovy` is the vertical field of view in radians and must be sent, or the picture is an extreme zoom.
  Axes: x left, y up, z forward. `GET` on these routes answers 501.
* `{"mode": "follow", "num": n}` is the game's own third-person view of a player. It cannot be directed: it does not
  stay on the player it is given, and `n` is neither the player's place in `/session` nor its `playerid`.
* `POST /ui_visibility {"enabled": false}` switches the game's overlay off.
* The game looks at its connections as each of its frames begins: it takes the requests that have come and answers
  each one to two frames after it arrived. So one request at a time reaches every second frame only (a game drawing
  32 frames a second then takes a new camera 16 times a second, and the picture judders), and a request that arrives
  just as a frame begins is used in that frame or the next, a toss-up (sent the moment the game's answers came, the
  camera stood still for a frame in one frame in four of those it moved in, by what the game reports in
  `player.vr_position`, and went twice as far in the next). `CameraLink` sends on six connections in turn, two
  requests for every frame of the game - 0.2 and 0.7 of a frame after the game's answers came, both worked out for
  the middle of the frame that begins next. Two, because the frame time is learnt from the moments the answers
  come: with requests half a (believed) frame apart they keep coming at every frame until what is believed is
  right. It turns like a camera on a tripod (round, and up or down), eased, never faster than 80 degrees a second
  and never steeper than 75 degrees.

`/session` in Echo Combat gives every player's head, hands and velocity 30 times a second, and where the game's
camera is (`player.vr_position`). Who has just been killed (`last_kill`) and the per-player `stats` come from the
[combat_api](https://github.com/Dualgame/combat_api) stats plugin; without it the camera still works but cannot tell
a player from the body it leaves behind for 6.7 s. `last_kill` gives the two players by name or, often, as
`playerid:N`: the low 16 bits of N are the player's `playerid` in `/session`.

## Files

| File | What it is |
|---|---|
| `spectator_camera.py` | The program: the sender (`CameraLink`), the celebration room and war room handling, and the loop that reads `/session`. Generated from the recorder. |
| `camera_director.py` | Decides what to show during play. Talks to nothing: `Director.tick(frame, now)` is given a `/session` frame and leaves the wanted camera in `pose`. |
| `map_geometry.py` | Generated data: a wall grid per map (0.5 m cells), the game's fixed cameras, payload routes, capture points. |
| `map_free.py` | Generated data: per map, the half-metre cubes players' heads have been in (in the map, and in its two war rooms), as grids of bits - where the camera may stand and see through. |
| `camera_test.py` | Checks of the camera code, no game needed: `python camera_test.py --quick`; without `--quick` it also runs four whole replays. |
| `live_test.py` | Checks the program as it runs, no game needed: starts `spectator_camera.py` against a stand-in for a game that plays a saved match in real time (war rooms, play, the settings file, celebration room, Ctrl+C), and checks every request it sent. About 100 s. |
| `camera_sim.py` | The comparison with the game's own camera over saved matches. By default it takes replays from before 2026-11-12, when the recorder still left the camera to the game; name replays to run it on others. |
| `build_static_cameras.py`, `build_map_geometry.py` | How `map_geometry.py` is made (see below). |
| `build_map_free.py` | How `map_free.py` is made (see below). |
| `ecranked_paths.py` | Where the test scripts look for replays: `data/Replays/<map>/*.echoreplay`, or under the `ECRANKED_DIR` folder. |

## Rebuilding the map data

`map_geometry.py` and `map_free.py` are in the repository, so this is only for a changed map or better data. Both
need saved replays (`data/Replays/<map>/*.echoreplay`, or under the `ECRANKED_DIR` folder); the program itself does not.

1. `python build_static_cameras.py` reads old replays (recorded with the game's own camera) and keeps every place the
   camera stood still in three or more of them: the level makers' fixed cameras. Writes `static_cameras.json`.
2. `python build_map_geometry.py` (needs numpy) turns the map models of the
   [3D replay viewer](https://github.com/vibinator/EchoCombat-Replay-Stats) (`app/frontend/public/maps3d/*.glb`, put
   them in a folder `maps3d` here) into wall grids, clears every cell a player has flown through, and prints how
   often real kills have a clear line by the grid (80-94 %, against 36-52 % for random pairs of enemies).
3. `python build_map_free.py count` reads all the saved replays, 1,000 of each map at a time, and counts in how many
   of them each half-metre cube had a player's head in it (`free_space/`; run it again to add new replays);
   `python build_map_free.py rooms` does the same for the war rooms (1,500 replays a map); `python build_map_free.py
   pack` writes `map_free.py` from those counts (8 replays for a line of sight to pass, 20 for the camera to stand).

## Limits

* **The models are open shells.** They have no ceilings and their objects are hollow, so a camera is never placed
  where they show open space (the first version did: 3 of 12 screenshots were black - above the roof, outside the
  map, inside a pillar). They are only used to guess whether a wall is between two points known to be inside the
  map, and that guess is wrong for 6-20 % of real kill lines.
* **What the game does with the camera** cannot be tested without a game: whether it takes a new camera for every
  frame it draws depends on the timing of a real game's frames. `live_test.py` checks what is sent and when, against
  a stand-in that takes requests the way a real game was seen to (as each of its frames begins; one that arrives
  just then goes either way); it cannot show the picture. The first stand-in was kinder than the game - it took
  every request the moment it came - and passed a sender that, live, left one frame in four of those the camera
  moved in without a new camera (the picture holds for a frame, then moves twice as far). What a real game did with
  its camera it says itself: `player.vr_position` and `vr_forward` in `/session`, read once for every frame.
* **Frame rates.** Against the stand-in at 30, 32 and 60 frames a second no frame in which the camera was moving
  went without a new camera (`python live_test.py --fps 60`). The requests are timed by sleeping, which is good to a
  fraction of a millisecond; a game drawing many more frames than 60 a second leaves little room for that, and that
  has not been tried.
* **A game that cannot keep up** (several games on one PC) shows every player jumping ahead along its flight every
  few seconds. That is in the game's own picture; no camera hides it.
* On Dyson the map model stops at x = +-66 m while players reach +-105 m: no wall guesses out there.
* **Where players have been is no wall model either.** Half-metre cubes cannot see a thin wall, and players fly
  through doors that are shut at other times; on 32 pictures labelled by hand it found none of the five that were
  blocked. It says only that a place is inside the map. In the war rooms players stand about in a small part of the
  room, so a line across its middle counts there when half of it is through visited cubes.

## Licence

No licence has been chosen for this project yet. `map_geometry.py` is derived from Echo VR's maps (Ready At Dawn /
Meta) by way of the replay viewer's models.
