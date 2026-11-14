#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include <cstdint>
#include <cstring>

#include <detours.h>

#include "combat_session_stats_core.h"

namespace {

struct GameJson {
    void* root;
    void* cache;
};

using CombatSerializerFn = void (*)(void* request, GameJson* json);
using KillTickerPlayerKilledFn =
    void (*)(void* kill_ticker, const void* message);
using JsonSetIntegerFn =
    void (*)(GameJson* json, const char* path, std::int64_t value);
using JsonSetRealFn =
    void (*)(GameJson* json, const char* path, float value);
using JsonSetStringFn =
    void (*)(GameJson* json, const char* path, const char* value);
using PlayerNameForEntrantFn =
    const char* (*)(const std::uint8_t* net, std::uint16_t entrant);

constexpr std::uintptr_t kCombatSerializerRva = 0x15c290;
constexpr std::uintptr_t kKillTickerPlayerKilledRva = 0xd264c0;
constexpr std::uintptr_t kPlayerNameForEntrantRva = 0x1c98c0;
constexpr std::uintptr_t kJsonSetIntegerRva = 0x5fd4f0;
constexpr std::uintptr_t kJsonSetRealRva = 0x5fdb10;
constexpr std::uintptr_t kJsonSetStringRva = 0x5fdb30;
constexpr DWORD kExpectedTimestamp = 0x6452dff6;
constexpr DWORD kExpectedImageSize = 0x2231000;
constexpr std::uint8_t kExpectedCombatPrologue[] = {
    0x48, 0x89, 0x54, 0x24, 0x10, 0x48, 0x89, 0x4c,
    0x24, 0x08, 0x55, 0x53, 0x56, 0x57, 0x41, 0x54,
};
constexpr std::uint8_t kExpectedKillTickerPrologue[] = {
    0x40, 0x53, 0x56, 0x48, 0x83, 0xec, 0x78, 0x48,
    0x8b, 0xf1, 0x48, 0x8b, 0xda, 0x48, 0x8b, 0x89,
};
constexpr std::uint8_t kExpectedPlayerNamePrologue[] = {
    0x48, 0x89, 0x5c, 0x24, 0x08, 0x57, 0x48, 0x83,
    0xec, 0x20, 0x0f, 0xb7, 0xfa, 0x48, 0x8b, 0xd9,
};

CombatSerializerFn g_combat_serializer = nullptr;
KillTickerPlayerKilledFn g_kill_ticker_player_killed = nullptr;
PlayerNameForEntrantFn g_player_name_for_entrant = nullptr;
JsonSetIntegerFn g_json_set_integer = nullptr;
JsonSetRealFn g_json_set_real = nullptr;
JsonSetStringFn g_json_set_string = nullptr;

SRWLOCK g_last_kill_lock = SRWLOCK_INIT;
echo_session_stats::LastKillState g_last_kill;

void DebugMessage(const char* message) {
    OutputDebugStringA("[ECHO.COMBAT-STATS] ");
    OutputDebugStringA(message);
    OutputDebugStringA("\n");
}

bool VerifyTarget(std::uint8_t* image) {
    if (image == nullptr) {
        return false;
    }

    const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(image);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) {
        return false;
    }
    const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(
        image + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE ||
        nt->FileHeader.Machine != IMAGE_FILE_MACHINE_AMD64 ||
        nt->FileHeader.TimeDateStamp != kExpectedTimestamp ||
        nt->OptionalHeader.SizeOfImage != kExpectedImageSize) {
        return false;
    }

    return std::memcmp(
               image + kCombatSerializerRva,
               kExpectedCombatPrologue,
               sizeof(kExpectedCombatPrologue)) == 0 &&
        std::memcmp(
               image + kKillTickerPlayerKilledRva,
               kExpectedKillTickerPrologue,
               sizeof(kExpectedKillTickerPrologue)) == 0 &&
        std::memcmp(
               image + kPlayerNameForEntrantRva,
               kExpectedPlayerNamePrologue,
               sizeof(kExpectedPlayerNamePrologue)) == 0;
}

void SetInteger(void* json, const char* path, std::int64_t value) {
    g_json_set_integer(
        static_cast<GameJson*>(json), path, value);
}

void SetReal(void* json, const char* path, float value) {
    g_json_set_real(static_cast<GameJson*>(json), path, value);
}

void SetString(void* json, const char* path, const char* value) {
    g_json_set_string(static_cast<GameJson*>(json), path, value);
}

void CaptureKillEvent(const void* message) {
    if (message == nullptr) {
        return;
    }
    const auto* message_bytes =
        static_cast<const std::uint8_t*>(message);
    const auto* payload = *reinterpret_cast<std::uint8_t* const*>(
        message_bytes + 0x10);
    if (payload == nullptr) {
        return;
    }

    const std::uint32_t killer_id =
        echo_session_stats::ReadUnaligned<std::uint32_t>(payload, 0x14);
    const std::uint32_t killed_id =
        echo_session_stats::ReadUnaligned<std::uint32_t>(payload, 0x10);
    const std::uint64_t weapon =
        echo_session_stats::ReadUnaligned<std::uint64_t>(payload, 0x08);

    AcquireSRWLockExclusive(&g_last_kill_lock);
    g_last_kill.Update(killer_id, killed_id, weapon);
    ReleaseSRWLockExclusive(&g_last_kill_lock);
}

echo_session_stats::KillEvent SnapshotLastKill() {
    AcquireSRWLockShared(&g_last_kill_lock);
    const echo_session_stats::KillEvent event =
        g_last_kill.Snapshot();
    ReleaseSRWLockShared(&g_last_kill_lock);
    return event;
}

void KillTickerPlayerKilledHook(void* kill_ticker, const void* message) {
    CaptureKillEvent(message);
    g_kill_ticker_player_killed(kill_ticker, message);
}

void CombatSerializerHook(void* request, GameJson* json) {
    // Preserve the complete stock combat document, including loadout fields.
    g_combat_serializer(request, json);

    if (request == nullptr || json == nullptr) {
        return;
    }
    const auto* request_bytes =
        static_cast<const std::uint8_t*>(request);
    const auto* net = *reinterpret_cast<std::uint8_t* const*>(
        request_bytes + 0x18);
    const echo_session_stats::JsonWriter writer{
        json,
        &SetInteger,
        &SetReal,
        &SetString,
    };
    echo_session_stats::AppendCombatSessionStats(net, writer);
    echo_session_stats::AppendLastKill(
        net,
        writer,
        SnapshotLastKill(),
        g_player_name_for_entrant);
}

bool InstallPatch() {
    auto* image =
        reinterpret_cast<std::uint8_t*>(GetModuleHandleW(nullptr));
    if (!VerifyTarget(image)) {
        DebugMessage("target fingerprint mismatch; hook not installed");
        return false;
    }

    g_combat_serializer = reinterpret_cast<CombatSerializerFn>(
        image + kCombatSerializerRva);
    g_kill_ticker_player_killed =
        reinterpret_cast<KillTickerPlayerKilledFn>(
            image + kKillTickerPlayerKilledRva);
    g_player_name_for_entrant =
        reinterpret_cast<PlayerNameForEntrantFn>(
            image + kPlayerNameForEntrantRva);
    g_json_set_integer = reinterpret_cast<JsonSetIntegerFn>(
        image + kJsonSetIntegerRva);
    g_json_set_real = reinterpret_cast<JsonSetRealFn>(
        image + kJsonSetRealRva);
    g_json_set_string = reinterpret_cast<JsonSetStringFn>(
        image + kJsonSetStringRva);

    if (DetourTransactionBegin() != NO_ERROR) {
        DebugMessage("DetourTransactionBegin failed");
        return false;
    }
    if (DetourUpdateThread(GetCurrentThread()) != NO_ERROR ||
        DetourAttach(
            reinterpret_cast<PVOID*>(&g_combat_serializer),
            reinterpret_cast<PVOID>(&CombatSerializerHook)) != NO_ERROR ||
        DetourAttach(
            reinterpret_cast<PVOID*>(&g_kill_ticker_player_killed),
            reinterpret_cast<PVOID>(&KillTickerPlayerKilledHook)) !=
            NO_ERROR) {
        DetourTransactionAbort();
        DebugMessage("DetourAttach failed");
        return false;
    }
    if (DetourTransactionCommit() != NO_ERROR) {
        DebugMessage("DetourTransactionCommit failed");
        return false;
    }

    DebugMessage("combat /session stats and kill-feed hooks installed");
    return true;
}

}  // namespace

BOOL APIENTRY DllMain(
    HMODULE module,
    DWORD reason,
    LPVOID /*reserved*/) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(module);
        DetourRestoreAfterWith();
        InstallPatch();
    }
    return TRUE;
}

// Detours requires an ordinal-one export for suspended-process injection.
extern "C" __declspec(dllexport) void DetoursExportPlaceholder() {}
