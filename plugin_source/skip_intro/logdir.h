// Stand-in for the logdir.h that skipintro.cpp was written against. The original was not passed on with the source
// and is not public; this one was written on 2026-11-14 so the file can be compiled again.
//
// Its only job is to fill in where SkipIntro.log goes. That path is only used in a build with /DECHOCOMBAT_LOG.
// The SkipIntro.dll that the recorder ships was built without it (none of its log messages are in the DLL), so
// for that build this function's result is never used and the stand-in changes nothing.
//
// The log goes to <game>\_local\echoCombatBetaLogs\<name>, as skipintro.cpp's header says. <game> is found from the
// game's exe, <game>\bin\win10\echovr.exe: 'levels' folders up from the exe's own folder count as <game>'s folder
// for levels >= 2 (the original's meaning of 'levels' is not known; skipintro.cpp passes 3).
#pragma once
#include <windows.h>
#include <stdio.h>
#include <string.h>

inline void EchoCombatLogPath(HMODULE /*self*/, int levels, const char *name, char *out, size_t size) {
    if (!out || size == 0) return;
    out[0] = '\0';
    char dir[MAX_PATH];
    DWORD n = GetModuleFileNameA(nullptr, dir, MAX_PATH);  // ...\bin\win10\echovr.exe
    if (n == 0 || n >= MAX_PATH) return;
    int up = levels < 2 ? 2 : levels - 1;                    // the exe's file name, then bin\win10
    for (int i = 0; i < up + 1; ++i) {
        char *slash = strrchr(dir, '\\');
        if (!slash) break;
        *slash = '\0';
    }
    char logs[MAX_PATH];
    if (snprintf(logs, sizeof(logs), "%s\\_local\\echoCombatBetaLogs", dir) < 0) return;
#ifdef ECHOCOMBAT_LOG  // only a logging build creates the folders: a normal build leaves the game folder alone
    char local[MAX_PATH];
    if (snprintf(local, sizeof(local), "%s\\_local", dir) >= 0) CreateDirectoryA(local, nullptr);
    CreateDirectoryA(logs, nullptr);
#endif
    snprintf(out, size, "%s\\%s", logs, name);
}
