// SkipIntro (client): the "oculus studios" / Ready At Dawn logos at startup go by in a blink.
//
// The logos are script 0x113c586f162df241 (a StreamingScript the menu level mnu_master
// loads as 113c586f162df241.dll; graph functions LogoIntro(logo_name, logo_show_time) and
// FadeInLogos). Each node of a script times itself against the script's clock, the
// context's +0x58, which the engine sets before it calls the script's per-frame update
// (0x3440: run every live node chain through follow_node_chain, 0x34b0).
// When the DLL loads (a loader notification, before the script runs) its update is
// replaced with a copy that runs the clock CLOCK_SCALE times faster: fades, holds and
// waits all finish that much sooner, and the menu shows as soon as the logos are done.
// Only this script is touched.
//
// The logos normally outlast the login, so the menu never shows its login page. Played
// fast they would end first and leave the player on "LOGIN FAILED / LOGGING IN" until the
// server answers. So the script is held (nothing on screen yet) until the netgame state
// (CR15NetGame::SetGameState hooked for the netgame, whose first dword is the state) is
// logged in or later, or an error the menu has to show, or LOGIN_WAIT_MS has gone by.
// Build with /DECHOCOMBAT_LOG for <game>\_local\echoCombatBetaLogs\SkipIntro.log.

#include <windows.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdarg.h>
#include "detours.h"
#include "logdir.h"

namespace {

constexpr uintptr_t SET_GAME_STATE_RVA = 0x1b8650;      // CR15NetGame::SetGameState(this, state)
constexpr uint8_t SET_GAME_STATE_BYTES[] = {0x40, 0x55, 0x57, 0x41, 0x57, 0x48, 0x8d, 0xac, 0x24, 0x80, 0xfc, 0xff, 0xff};
constexpr int STATE_LOGGING_IN = 2;                     // 3 = logged in, then loading global, lobby, ...
constexpr DWORD LOGIN_WAIT_MS = 15000;

constexpr wchar_t SCRIPT_DLL[] = L"113c586f162df241.dll";
constexpr uintptr_t UPDATE_RVA = 0x3440;                // uint64 (ctx): per-frame update
constexpr uintptr_t FOLLOW_RVA = 0x34b0;                // uint64 (entry): run one node chain
constexpr uint8_t UPDATE_BYTES[] = {0x48, 0x89, 0x5c, 0x24, 0x08, 0x48, 0x89, 0x74, 0x24, 0x10, 0x57, 0x48, 0x83, 0xec, 0x20};
constexpr uint8_t FOLLOW_BYTES[] = {0x40, 0x53, 0x48, 0x83, 0xec, 0x20, 0x48, 0x83, 0x79, 0x10, 0xff};
constexpr int64_t CLOCK_SCALE = 40;

// script context / node entry layout (from 0x3380 / 0x3440 / 0x34b0)
constexpr uintptr_t CTX_CLOCK = 0x58;                   // int64
constexpr uintptr_t CTX_ENTRIES = 0x70;                 // node entry array
constexpr int ENTRIES = 8;
constexpr uintptr_t ENTRY_SIZE = 0xe0;
constexpr uintptr_t ENTRY_NODE = 0x10;                  // -1: free
constexpr uintptr_t ENTRY_WAITING = 0xd0;               // -1: not waiting on a caller
constexpr uintptr_t ENTRY_CALLED = 0xd8;                // byte: run by its caller, not here

char g_log_path[MAX_PATH];

void Log(const char *fmt, ...) {
#ifdef ECHOCOMBAT_LOG
    FILE *f = nullptr;
    if (fopen_s(&f, g_log_path, "a") != 0 || !f) return;
    SYSTEMTIME t;
    GetLocalTime(&t);
    fprintf(f, "[%02d:%02d:%02d.%03d] ", t.wHour, t.wMinute, t.wSecond, t.wMilliseconds);
    va_list args;
    va_start(args, fmt);
    vfprintf(f, fmt, args);
    va_end(args);
    fputc('\n', f);
    fclose(f);
#else
    (void)fmt;
#endif
}

// --- the netgame's state ------------------------------------------------------------------
using set_state_fn = void (*)(int *netgame, int state);
set_state_fn Real_SetGameState;
int *volatile g_netgame;

void Hooked_SetGameState(int *netgame, int state) {
    g_netgame = netgame;
    Real_SetGameState(netgame, state);
}

void HookNetGame() {
    uint8_t *exe = (uint8_t *)GetModuleHandleW(nullptr);
    // Another plugin may have hooked it already (a 5-byte jmp): check the bytes after that.
    if (memcmp(exe + SET_GAME_STATE_RVA + 5, SET_GAME_STATE_BYTES + 5, sizeof(SET_GAME_STATE_BYTES) - 5) != 0 ||
        (exe[SET_GAME_STATE_RVA] != 0xe9 && memcmp(exe + SET_GAME_STATE_RVA, SET_GAME_STATE_BYTES, 5) != 0)) {
        Log("not the expected echovr.exe build: logos not held for the login");
        return;
    }
    Real_SetGameState = (set_state_fn)(exe + SET_GAME_STATE_RVA);
    DetourTransactionBegin();
    DetourUpdateThread(GetCurrentThread());
    DetourAttach(&(PVOID &)Real_SetGameState, Hooked_SetGameState);
    LONG rc = DetourTransactionCommit();
    if (rc != NO_ERROR) Log("SetGameState hook failed (%ld)", rc);
}

// True while the login is still going and the logos should wait for it.
bool WaitingForLogin() {
    static DWORD first = GetTickCount();
    if (!Real_SetGameState || GetTickCount() - first > LOGIN_WAIT_MS) return false;
    int *ng = g_netgame;
    if (!ng) return true;                               // not even logging in yet
    int state = *ng;
    static int last = -1000;
    if (state != last) Log("waiting, netgame state %d", last = state);
    return state >= 0 && state <= STATE_LOGGING_IN;
}

// --- the logo script ------------------------------------------------------------------------
using follow_fn = uint64_t (*)(uint8_t *entry);
follow_fn g_follow;
int64_t g_first = INT64_MIN;                            // the real clock at the first update
int64_t g_release = INT64_MIN;                          // ... when the login let the logos go

// 0x3440 with a faster clock, held until the login is done. While held the chains are
// counted but not run (a count of 0 tells the engine the script is finished), and the
// script's clock stands still at the first update.
uint64_t Update(uint8_t *ctx) {
    int64_t &clock = *(int64_t *)(ctx + CTX_CLOCK);
    int64_t real = clock;
    if (g_first == INT64_MIN) g_first = real;
    bool hold = false;
    if (g_release == INT64_MIN) {
        if (WaitingForLogin()) hold = true;
        else {
            g_release = real;
            Log("logos start, netgame state %d", g_netgame ? *g_netgame : -1000);
        }
    }
    if (!hold) clock = g_first + (real - g_release) * CLOCK_SCALE;
    uint64_t ran = 0;
    uint8_t *entries = *(uint8_t **)(ctx + CTX_ENTRIES);
    for (int i = 0; i < ENTRIES; ++i) {
        uint8_t *e = entries + i * ENTRY_SIZE;
        if (e[ENTRY_CALLED] == 0 && *(int64_t *)(e + ENTRY_WAITING) == -1 && *(int64_t *)(e + ENTRY_NODE) != -1) {
            ++ran;
            if (!hold) g_follow(e);
        }
    }
    clock = real;
    return ran;
}

void Patch(uint8_t *base) {
    uint8_t *at = base + UPDATE_RVA;
    if (memcmp(at, UPDATE_BYTES, sizeof(UPDATE_BYTES)) != 0 ||
        memcmp(base + FOLLOW_RVA, FOLLOW_BYTES, sizeof(FOLLOW_BYTES)) != 0) {
        Log("%ls at %p is not the expected build: left alone", SCRIPT_DLL, base);
        return;
    }
    g_follow = (follow_fn)(base + FOLLOW_RVA);
    g_first = g_release = INT64_MIN;
    uint8_t jump[14] = {0xff, 0x25, 0, 0, 0, 0};          // jmp qword ptr [rip]; dq Update
    uintptr_t to = (uintptr_t)&Update;
    memcpy(jump + 6, &to, sizeof(to));
    DWORD old;
    if (!VirtualProtect(at, sizeof(jump), PAGE_EXECUTE_READWRITE, &old)) {
        Log("VirtualProtect failed (%lu)", GetLastError());
        return;
    }
    memcpy(at, jump, sizeof(jump));
    VirtualProtect(at, sizeof(jump), old, &old);
    FlushInstructionCache(GetCurrentProcess(), at, sizeof(jump));
    Log("%ls at %p: clock x%lld", SCRIPT_DLL, base, (long long)CLOCK_SCALE);
}

// --- loader notifications (ntdll, not in the SDK headers) ---------------------------------
struct UNICODE_STR { USHORT Length, MaximumLength; PWSTR Buffer; };
struct DLL_NOTIFICATION_DATA { ULONG Flags; const UNICODE_STR *FullDllName, *BaseDllName; PVOID DllBase; ULONG SizeOfImage; };
constexpr ULONG DLL_NOTIFICATION_LOADED = 1;
using notify_fn = VOID(CALLBACK *)(ULONG reason, const DLL_NOTIFICATION_DATA *data, PVOID context);
using register_fn = LONG(NTAPI *)(ULONG flags, notify_fn fn, PVOID context, PVOID *cookie);

VOID CALLBACK OnDll(ULONG reason, const DLL_NOTIFICATION_DATA *data, PVOID) {
    if (reason != DLL_NOTIFICATION_LOADED || !data || !data->BaseDllName) return;
    const UNICODE_STR *name = data->BaseDllName;
    size_t len = wcslen(SCRIPT_DLL);
    if (name->Length / sizeof(wchar_t) != len || _wcsnicmp(name->Buffer, SCRIPT_DLL, len) != 0) return;
    Patch((uint8_t *)data->DllBase);
}

}  // namespace

BOOL APIENTRY DllMain(HMODULE self, DWORD reason, LPVOID) {
    if (reason != DLL_PROCESS_ATTACH) return TRUE;
    DisableThreadLibraryCalls(self);
    EchoCombatLogPath(self, 3, "SkipIntro.log", g_log_path, sizeof(g_log_path));
    // The script may already be in (a plugin loaded late): patch it now.
    HookNetGame();
    if (HMODULE m = GetModuleHandleW(SCRIPT_DLL)) Patch((uint8_t *)m);
    auto reg = (register_fn)GetProcAddress(GetModuleHandleW(L"ntdll.dll"), "LdrRegisterDllNotification");
    PVOID cookie = nullptr;
    LONG rc = reg ? reg(0, OnDll, nullptr, &cookie) : -1;
    Log(rc == 0 ? "watching for %ls" : "could not watch for %ls", SCRIPT_DLL);
    return TRUE;
}
