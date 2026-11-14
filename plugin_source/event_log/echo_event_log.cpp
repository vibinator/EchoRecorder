// EchoEventLog.dll - discovery logger for Echo VR (echovr.exe 34.4.631547.1).
// Hooks the game's network message dispatcher (RVA 0xf80860) and appends one JSON line per received message:
//   {"t":<ms>,"sym":"0x...","name":"<message name or empty>","peer":<id>,"size":<bytes>,"hex":"<first bytes>"}
// Read-only: it copies the payload and calls the original function unchanged.
// Each run of the game starts with one clock line, so "t" can be turned into real time without any other source:
//   {"t":0,"sym":"0x0000000000000000","name":"_clock","peer":0,"size":0,"hex":"","wall_ms":<Unix ms when t was 0>}
// Log folder: %ECHO_EVENT_LOG_DIR% or %LOCALAPPDATA%\EchoEventLog, file events-<pid>.jsonl
#include <windows.h>
#include <detours.h>

#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <mutex>
#include <string>
#include <unordered_set>
#include <unordered_map>

namespace {

constexpr std::uintptr_t kDispatchRva = 0xf80860;   // void(registry, symbol, ?, peer, payload, size)
constexpr std::uintptr_t kNameHashRva = 0x107f80;   // u64(const char*)
constexpr std::uintptr_t kMixRva = 0x107fd0;        // u64(u64, u64)
constexpr std::uint64_t kMessageSeed = 0x6d451003fb4b172eULL;
constexpr std::uint32_t kTimestamp = 0x6452dff6;
constexpr std::uint32_t kImageSize = 0x2231000;
constexpr size_t kMaxPayload = 16384;  // rare large messages are kept whole; common ones are small

using DispatchFn = void (*)(long long, unsigned long long, unsigned long long, unsigned long long, const void*,
                            long long);
using NameHashFn = std::uint64_t (*)(const char*);
using MixFn = std::uint64_t (*)(std::uint64_t, std::uint64_t);

const char* const kNames[] = {
#include "names.inc"
};

struct Entry {
    std::uint64_t ms, sym, peer;
    std::uint64_t size;
    std::string bytes;
};

// High-volume messages that are already in the replay frames (poses, pings, voice, physics) - skipped unless
// ECHO_EVENT_LOG_ALL=1. The set is published by the writer thread once the game's own hash function has run.
const char* const kSkipNames[] = {"R15NetUserPingEstMsg", "R15NetPhysicsSimStateEvent", "R15NetPlayerStateMsg",
                                  "R15NetUserVoipEvent", "R15NetServerFrameMsg",
                                  "R15NetReplicatedDeltaUnreliableVars", "R15NetTouchStateEvent"};
std::atomic<std::unordered_set<std::uint64_t>*> g_skip{nullptr};

DispatchFn g_original = nullptr;
std::mutex g_lock;
std::deque<Entry> g_queue;
std::atomic<bool> g_run{true};
HANDLE g_thread = nullptr;
std::uint8_t* g_image = nullptr;
LARGE_INTEGER g_freq, g_start;
std::uint64_t g_startWallMs = 0;  // Unix time in ms at the moment g_start was read

std::uint64_t WallClockMs() {
    FILETIME ft;
    GetSystemTimePreciseAsFileTime(&ft);
    const std::uint64_t ticks = (static_cast<std::uint64_t>(ft.dwHighDateTime) << 32) | ft.dwLowDateTime;
    return (ticks - 116444736000000000ULL) / 10000;  // 100 ns ticks since 1601 -> ms since 1970
}

void WriteClockLine(FILE* f) {
    fprintf(f, "{\"t\":0,\"sym\":\"0x0000000000000000\",\"name\":\"_clock\",\"peer\":0,\"size\":0,\"hex\":\"\",\"wall_ms\":%llu}\n",
            (unsigned long long)g_startWallMs);
    fflush(f);
}

void Debug(const char* text) { OutputDebugStringA((std::string("[EchoEventLog] ") + text).c_str()); }

void Hook(long long registry, unsigned long long sym, unsigned long long p3, unsigned long long peer,
          const void* payload, long long size) {
    if (auto* skip = g_skip.load(std::memory_order_acquire)) {
        if (skip->count(sym)) {
            g_original(registry, sym, p3, peer, payload, size);
            return;
        }
    }
    Entry e;
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    e.ms = static_cast<std::uint64_t>((now.QuadPart - g_start.QuadPart) * 1000 / g_freq.QuadPart);
    e.sym = sym;
    e.peer = peer;
    e.size = size > 0 ? static_cast<std::uint64_t>(size) : 0;
    if (payload && size > 0)
        e.bytes.assign(static_cast<const char*>(payload), static_cast<size_t>(size) < kMaxPayload ? size : kMaxPayload);
    {
        std::lock_guard<std::mutex> guard(g_lock);
        if (g_queue.size() < 200000) g_queue.push_back(std::move(e));
    }
    g_original(registry, sym, p3, peer, payload, size);
}

std::string FolderPath() {
    char buf[MAX_PATH];
    if (GetEnvironmentVariableA("ECHO_EVENT_LOG_DIR", buf, MAX_PATH) > 0) return buf;
    if (GetEnvironmentVariableA("LOCALAPPDATA", buf, MAX_PATH) > 0) return std::string(buf) + "\\EchoEventLog";
    return ".";
}

DWORD WINAPI Writer(LPVOID) {
    std::unordered_map<std::uint64_t, std::string> names;
    auto hashName = reinterpret_cast<NameHashFn>(g_image + kNameHashRva);
    auto mix = reinterpret_cast<MixFn>(g_image + kMixRva);
    for (const char* n : kNames) names.emplace(mix(kMessageSeed, hashName(n)), n);

    char allFlag[8];
    if (GetEnvironmentVariableA("ECHO_EVENT_LOG_ALL", allFlag, sizeof(allFlag)) == 0) {
        auto* skip = new std::unordered_set<std::uint64_t>();
        for (const char* n : kSkipNames) skip->insert(mix(kMessageSeed, hashName(n)));
        g_skip.store(skip, std::memory_order_release);
    }
    std::string dir = FolderPath();
    CreateDirectoryA(dir.c_str(), nullptr);
    {   // symbols.csv: every message name this DLL knows with its hash as computed by the game's own functions
        FILE* sym = fopen((dir + "\\symbols.csv").c_str(), "wb");
        if (sym) {
            fprintf(sym, "kind,hex,name\n");
            for (const char* n : kNames) {
                fprintf(sym, "message,0x%016llx,%s\n", (unsigned long long)mix(kMessageSeed, hashName(n)), n);
                fprintf(sym, "name_hash,0x%016llx,%s\n", (unsigned long long)hashName(n), n);
            }
            fclose(sym);
        }
    }
    FILE* f = fopen((dir + "\\events-" + std::to_string(GetCurrentProcessId()) + ".jsonl").c_str(), "ab");
    if (!f) {
        Debug("could not open the log file");
        return 1;
    }
    WriteClockLine(f);  // before any event of this run (the file is appended to if the process id is re-used)
    static const char hex[] = "0123456789abcdef";
    while (true) {
        std::deque<Entry> batch;
        {
            std::lock_guard<std::mutex> guard(g_lock);
            batch.swap(g_queue);
        }
        for (const Entry& e : batch) {
            auto it = names.find(e.sym);
            std::string hx;
            for (unsigned char c : e.bytes) {
                hx += hex[c >> 4];
                hx += hex[c & 15];
            }
            fprintf(f, "{\"t\":%llu,\"sym\":\"0x%016llx\",\"name\":\"%s\",\"peer\":%llu,\"size\":%llu,\"hex\":\"%s\"}\n",
                    (unsigned long long)e.ms, (unsigned long long)e.sym, it == names.end() ? "" : it->second.c_str(),
                    (unsigned long long)e.peer, (unsigned long long)e.size, hx.c_str());
        }
        fflush(f);
        if (!g_run.load() && batch.empty()) break;
        Sleep(250);
    }
    fclose(f);
    return 0;
}

bool Install() {
    // Opt-in: only games started with ECHO_EVENT_LOG=1 in their environment log anything (APICapture sets it for
    // its spectator games), so your own game and other launches are never touched.
    char flag[8];
    if (GetEnvironmentVariableA("ECHO_EVENT_LOG", flag, sizeof(flag)) == 0) return false;
    g_image = reinterpret_cast<std::uint8_t*>(GetModuleHandleW(nullptr));
    auto dos = reinterpret_cast<IMAGE_DOS_HEADER*>(g_image);
    auto nt = reinterpret_cast<IMAGE_NT_HEADERS64*>(g_image + dos->e_lfanew);
    if (nt->FileHeader.TimeDateStamp != kTimestamp || nt->OptionalHeader.SizeOfImage != kImageSize ||
        nt->FileHeader.Machine != IMAGE_FILE_MACHINE_AMD64) {
        Debug("not the supported echovr.exe build; hook not installed");
        return false;
    }
    QueryPerformanceFrequency(&g_freq);
    QueryPerformanceCounter(&g_start);
    g_startWallMs = WallClockMs();
    g_original = reinterpret_cast<DispatchFn>(g_image + kDispatchRva);
    if (DetourTransactionBegin() != NO_ERROR) return false;
    DetourUpdateThread(GetCurrentThread());
    if (DetourAttach(reinterpret_cast<PVOID*>(&g_original), reinterpret_cast<PVOID>(&Hook)) != NO_ERROR) {
        DetourTransactionAbort();
        Debug("DetourAttach failed");
        return false;
    }
    if (DetourTransactionCommit() != NO_ERROR) {
        Debug("DetourTransactionCommit failed");
        return false;
    }
    g_thread = CreateThread(nullptr, 0, Writer, nullptr, 0, nullptr);
    Debug("hook installed");
    return true;
}

}  // namespace

BOOL APIENTRY DllMain(HMODULE, DWORD reason, LPVOID) {
    if (DetourIsHelperProcess()) return TRUE;
    if (reason == DLL_PROCESS_ATTACH) {
        DetourRestoreAfterWith();
        Install();
    }
    return TRUE;
}

// Detours requires an ordinal-one export for suspended-process injection.
extern "C" __declspec(dllexport) void DetoursExportPlaceholder() {}
