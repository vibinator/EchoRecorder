# SkipIntro.dll

Plays the "oculus studios" / Ready At Dawn logos at the game's start 40 times faster, and holds them until the login is done. A spectator game reaches multiplayer about 10 s sooner (see `SKIP_INTRO` in `app/APICapture.py`).

- `skipintro.cpp` was given to the owner by someone else (the file `E:\skipintro (1).cpp`, dated 2026-11-10 12:16, 16 s before the shipped DLL). It states no licence, so keep it in a private repo unless its author agrees otherwise.
- `logdir.h` is a stand-in written here, because the original didn't come with the source. See the comment at its top. It only matters for a logging build (`/DECHOCOMBAT_LOG`), which the shipped DLL is not.
- Build: `..\build_skip_intro.bat` (Visual Studio C++ Build Tools). It hasn't been run yet. A rebuilt DLL should import only `KERNEL32.dll` and export nothing, like the shipped one.
- The built DLL the recorder uses is `app/plugins/SkipIntro.dll` (171,008 bytes, SHA-256 `A906A8D5...C70AA1`).
