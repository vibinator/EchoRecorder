#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>

namespace echo_session_stats {

// Installed PC build 34.4.631547.1 runtime-layout constants.
constexpr std::size_t kMappingExtentOffset = 0xdc;
constexpr std::size_t kEntrantCountOffset = 0xe2;
constexpr std::size_t kHandleTableOffset = 0x138;
constexpr std::size_t kEntrantArrayOffset = 0x178;
constexpr std::size_t kEntrantStride = 0x250;
constexpr std::size_t kMatchStatsObjectOffset = 0x7098;
constexpr std::size_t kStatsSlotStride = 0x4d08;
constexpr std::size_t kAccumulationControlOffset = 0x1c;
constexpr std::size_t kValueOffset = 0x20;
constexpr std::size_t kSampleCountOffset = 0x24;
constexpr std::uint16_t kHandleCount = 16;
constexpr std::uint16_t kStatsSlotCount = 32;
constexpr std::uint16_t kMaxEntrants = 32;

// These are the control words used by the arena serializer. A value of five
// means that the raw value is divided by the sample count before emission.
constexpr std::int32_t kAverageControl = 5;

// Cross-checks against the installed arena serializer's directly observed
// Points and PossessionTime pointer triplets.
static_assert(
    kMatchStatsObjectOffset + 0x1f0 + kAccumulationControlOffset ==
    0x72a4);
static_assert(
    kMatchStatsObjectOffset + 0x4f0 + kAccumulationControlOffset ==
    0x75a4);

struct StatSpec {
    const char* json_name;
    std::size_t record_offset;
    bool is_real;
    // False for values where a team sum means nothing (streaks, ratios):
    // they are emitted per player only.
    bool team_total = true;
};

constexpr StatSpec kStats[] = {
    {"kills", 0x580, false},
    {"assists", 0x5b0, false},
    {"deaths", 0x5e0, false},
    {"damage", 0x610, true},
    // The in-game scoreboard labels CombatDamageAbsorbed as "DAMAGE TAKEN".
    // CombatDamageTaken is retained separately because it is a distinct engine
    // record and was observed not to advance with the scoreboard value.
    {"damage_taken", 0x9d0, true},
    {"damage_taken_raw", 0x640, true},
    {"eliminations", 0x670, false},
    // Payload/objective records.
    {"objective_eliminations", 0x6a0, false},
    {"objective_time", 0x6d0, true},
    {"objective_damage", 0x700, true},
    // Point-capture records.
    {"hill_captures", 0xa00, false},
    {"hill_defends", 0xa30, false},
    // Remaining records registered by the stat constructor (RVA 0x148900 to
    // 0x148c84); offsets and int/real kinds read from its arguments.
    {"best_elimination_streak", 0x730, false, false},
    {"healing", 0x760, true},
    {"healing_received", 0x790, true},
    {"teammate_healing", 0x7c0, true},
    {"stuns", 0x7f0, false},
    {"stuns_received", 0x820, false},
    {"scans", 0x850, false},
    {"scans_received", 0x880, false},
    {"suicides", 0x8b0, false},
    {"self_damage", 0x8e0, true},
    {"current_elimination_streak", 0x910, false, false},
    {"elimination_death_ratio", 0x940, true, false},
    {"solo_kills", 0x970, false},
    {"headshot_kills", 0x9a0, false},
};

using SetIntegerFn = void (*)(void* json, const char* path, std::int64_t value);
using SetRealFn = void (*)(void* json, const char* path, float value);
using SetStringFn = void (*)(void* json, const char* path, const char* value);

struct JsonWriter {
    void* json;
    SetIntegerFn set_integer;
    SetRealFn set_real;
    SetStringFn set_string;
};

struct AppendResult {
    std::uint16_t entrants_seen;
    std::uint16_t players_emitted;
    std::uint16_t players_with_stats;
};

struct KillEvent {
    bool valid;
    std::uint32_t killer_id;
    std::uint32_t killed_id;
    std::uint64_t weapon;
};

struct LastKillState {
    KillEvent event{};

    void Update(
        std::uint32_t killer_id,
        std::uint32_t killed_id,
        std::uint64_t weapon) {
        event = {true, killer_id, killed_id, weapon};
    }

    KillEvent Snapshot() const {
        return event;
    }
};

using PlayerNameForEntrantFn =
    const char* (*)(const std::uint8_t* net, std::uint16_t entrant);

constexpr std::size_t IntegerStatCount() {
    std::size_t count = 0;
    for (const StatSpec& spec : kStats) {
        if (!spec.is_real) {
            ++count;
        }
    }
    return count;
}

constexpr std::size_t RealStatCount() {
    std::size_t count = 0;
    for (const StatSpec& spec : kStats) {
        if (spec.is_real) {
            ++count;
        }
    }
    return count;
}

constexpr std::size_t kIntegerStatCount = IntegerStatCount();
constexpr std::size_t kRealStatCount = RealStatCount();
static_assert(kIntegerStatCount == 16);
static_assert(kRealStatCount == 10);

template <typename T>
inline T ReadUnaligned(const std::uint8_t* base, std::size_t offset) {
    T value{};
    std::memcpy(&value, base + offset, sizeof(value));
    return value;
}

inline std::uint16_t TeamForPackedEntrant(std::uint16_t packed) {
    const std::uint16_t raw_team = static_cast<std::uint16_t>((packed >> 10) & 7);
    return raw_team < 5 ? raw_team : UINT16_MAX;
}

inline bool ResolveStatsSlot(
    const std::uint8_t* net,
    std::uint16_t entrant_index,
    std::uint16_t packed,
    std::uint16_t mapping_extent,
    std::uint16_t* stats_slot) {
    if (entrant_index >= mapping_extent) {
        return false;
    }

    const std::uint16_t handle = static_cast<std::uint16_t>(packed & 0x1f);
    if (handle >= kHandleCount) {
        return false;
    }

    const std::size_t handle_offset =
        kHandleTableOffset + static_cast<std::size_t>(handle) * 4;
    const std::uint16_t resolved_index =
        ReadUnaligned<std::uint16_t>(net, handle_offset);
    const std::uint16_t generation =
        ReadUnaligned<std::uint16_t>(net, handle_offset + 2);
    if (generation == UINT16_MAX || resolved_index == UINT16_MAX ||
        resolved_index >= mapping_extent ||
        resolved_index >= kMaxEntrants) {
        return false;
    }

    const std::uint16_t resolved_packed = ReadUnaligned<std::uint16_t>(
        net,
        kEntrantArrayOffset +
            static_cast<std::size_t>(resolved_index) * kEntrantStride);
    const std::uint16_t slot =
        static_cast<std::uint16_t>(resolved_packed & 0x1f);
    if (slot >= kStatsSlotCount) {
        return false;
    }

    *stats_slot = slot;
    return true;
}

inline std::int64_t ReadIntegerStat(
    const std::uint8_t* net,
    std::uint16_t stats_slot,
    const StatSpec& spec) {
    const std::size_t record =
        kMatchStatsObjectOffset +
        static_cast<std::size_t>(stats_slot) * kStatsSlotStride;
    const std::size_t control_address =
        record + spec.record_offset + kAccumulationControlOffset;
    const std::int32_t accumulation =
        ReadUnaligned<std::int32_t>(net, control_address);
    std::uint32_t value =
        ReadUnaligned<std::uint32_t>(
            net, record + spec.record_offset + kValueOffset);
    const std::uint32_t samples =
        ReadUnaligned<std::uint32_t>(
            net, record + spec.record_offset + kSampleCountOffset);
    if (accumulation == kAverageControl) {
        value = samples == 0 ? 0 : value / samples;
    }
    return static_cast<std::int64_t>(static_cast<std::int32_t>(value));
}

inline float ReadRealStat(
    const std::uint8_t* net,
    std::uint16_t stats_slot,
    const StatSpec& spec) {
    const std::size_t record =
        kMatchStatsObjectOffset +
        static_cast<std::size_t>(stats_slot) * kStatsSlotStride;
    const std::size_t control_address =
        record + spec.record_offset + kAccumulationControlOffset;
    const std::int32_t accumulation =
        ReadUnaligned<std::int32_t>(net, control_address);
    float value = ReadUnaligned<float>(
        net, record + spec.record_offset + kValueOffset);
    const std::uint32_t samples =
        ReadUnaligned<std::uint32_t>(
            net, record + spec.record_offset + kSampleCountOffset);
    if (accumulation == kAverageControl) {
        value = samples == 0 ? 0.0f : value / static_cast<float>(samples);
    }
    return value;
}

inline void FormatPlayerPath(
    char (&path)[128],
    std::uint16_t team,
    std::uint16_t player,
    const char* stat) {
    std::snprintf(
        path,
        sizeof(path),
        "teams[%hu]|players[%hu]|stats|%s",
        team,
        player,
        stat);
}

inline void FormatTeamPath(
    char (&path)[128],
    std::uint16_t team,
    const char* stat) {
    std::snprintf(path, sizeof(path), "teams[%hu]|stats|%s", team, stat);
}

inline bool FindEntrantByPlayerId(
    const std::uint8_t* net,
    std::uint32_t player_id,
    std::uint16_t* entrant_index) {
    if (net == nullptr || entrant_index == nullptr ||
        player_id > 0x1f) {
        return false;
    }

    const std::uint16_t entrant_count = std::min(
        ReadUnaligned<std::uint16_t>(net, kEntrantCountOffset),
        kMaxEntrants);
    for (std::uint16_t entrant = 0; entrant < entrant_count; ++entrant) {
        const std::uint16_t packed = ReadUnaligned<std::uint16_t>(
            net,
            kEntrantArrayOffset +
                static_cast<std::size_t>(entrant) * kEntrantStride);
        if (TeamForPackedEntrant(packed) < 3 &&
            static_cast<std::uint32_t>(packed & 0x1f) == player_id) {
            *entrant_index = entrant;
            return true;
        }
    }
    return false;
}

inline const char* KnownKillSource(std::uint64_t weapon) {
    struct KnownSymbol {
        std::uint64_t value;
        const char* name;
    };
    constexpr KnownSymbol kKnownSymbols[] = {
        {UINT64_C(0x2fc487904a734284), "shotgun"},
        {UINT64_C(0x2fd09d9a5075538f), "grenade"},
        {UINT64_C(0x2fd5839e4d605298), "blaster"},
        {UINT64_C(0x2fd69c8c5f615b9e), "assault"},
        {UINT64_C(0x41d2d5321928020a), "rocket"},
        {UINT64_C(0x5b370a0a8f236fe0), "r15_ord_burst"},
        {UINT64_C(0x5b370a0c883e72f1), "r15_ord_drone"},
        {UINT64_C(0xa2ca32a57a66308c), "r15_ord_stun"},
        {UINT64_C(0xc8c33e4829670bbe), "stun"},
        {UINT64_C(0xc8e8d0b1a894e7fe), "det"},
        {UINT64_C(0xd5ebbf55f4b0e0b6), "r15_ord_dot"},
        {UINT64_C(0xd5ebbf55f4b0eab6), "r15_ord_det"},
        {UINT64_C(0xd5ebbf55f4b5fda1), "r15_ord_arc"},
        {UINT64_C(0xd5ebbf55f4b8e0a1), "r15_ord_loc"},
        {UINT64_C(0xe32dc7c9da8051a4), "scout"},
    };
    for (const KnownSymbol& symbol : kKnownSymbols) {
        if (symbol.value == weapon) {
            return symbol.name;
        }
    }
    return nullptr;
}

inline void FormatPlayerIdentity(
    char (&identity)[64],
    const std::uint8_t* net,
    std::uint32_t player_id,
    PlayerNameForEntrantFn player_name_for_entrant) {
    std::uint16_t entrant = 0;
    const char* name = nullptr;
    if (player_name_for_entrant != nullptr &&
        FindEntrantByPlayerId(net, player_id, &entrant)) {
        name = player_name_for_entrant(net, entrant);
    }
    if (name != nullptr && name[0] != '\0') {
        std::snprintf(identity, sizeof(identity), "%s", name);
    } else {
        std::snprintf(
            identity, sizeof(identity), "playerid:%u", player_id);
    }
}

inline void AppendLastKill(
    const std::uint8_t* net,
    const JsonWriter& writer,
    const KillEvent& event,
    PlayerNameForEntrantFn player_name_for_entrant) {
    if (writer.json == nullptr || writer.set_string == nullptr) {
        return;
    }

    if (!event.valid) {
        writer.set_string(writer.json, "last_kill|killer", "");
        writer.set_string(writer.json, "last_kill|killed", "");
        writer.set_string(writer.json, "last_kill|killed_with", "");
        return;
    }

    char killer[64]{};
    char killed[64]{};
    FormatPlayerIdentity(
        killer,
        net,
        event.killer_id,
        player_name_for_entrant);
    FormatPlayerIdentity(
        killed,
        net,
        event.killed_id,
        player_name_for_entrant);
    writer.set_string(writer.json, "last_kill|killer", killer);
    writer.set_string(writer.json, "last_kill|killed", killed);

    const char* known_source = KnownKillSource(event.weapon);
    if (known_source != nullptr) {
        writer.set_string(
            writer.json, "last_kill|killed_with", known_source);
    } else {
        char source[24]{};
        std::snprintf(
            source,
            sizeof(source),
            "0x%016llx",
            static_cast<unsigned long long>(event.weapon));
        writer.set_string(
            writer.json, "last_kill|killed_with", source);
    }
}

inline AppendResult AppendCombatSessionStats(
    const std::uint8_t* net,
    const JsonWriter& writer) {
    AppendResult result{};
    if (net == nullptr || writer.json == nullptr ||
        writer.set_integer == nullptr || writer.set_real == nullptr) {
        return result;
    }

    const std::uint16_t reported_count =
        ReadUnaligned<std::uint16_t>(net, kEntrantCountOffset);
    const std::uint16_t mapping_extent =
        ReadUnaligned<std::uint16_t>(net, kMappingExtentOffset);
    const std::uint16_t entrant_count =
        std::min(reported_count, kMaxEntrants);
    result.entrants_seen = entrant_count;

    std::uint16_t team_player_counts[3]{};
    std::int64_t integer_totals[3][kIntegerStatCount]{};
    float real_totals[3][kRealStatCount]{};

    for (std::uint16_t entrant = 0; entrant < entrant_count; ++entrant) {
        const std::uint16_t packed = ReadUnaligned<std::uint16_t>(
            net,
            kEntrantArrayOffset +
                static_cast<std::size_t>(entrant) * kEntrantStride);
        const std::uint16_t team = TeamForPackedEntrant(packed);
        if (team >= 3) {
            continue;
        }

        const std::uint16_t player_index = team_player_counts[team]++;
        ++result.players_emitted;

        std::uint16_t stats_slot = 0;
        const bool has_stats = ResolveStatsSlot(
            net, entrant, packed, mapping_extent, &stats_slot);
        if (has_stats) {
            ++result.players_with_stats;
        }

        std::size_t integer_index = 0;
        std::size_t real_index = 0;
        for (const StatSpec& spec : kStats) {
            char path[128]{};
            FormatPlayerPath(path, team, player_index, spec.json_name);
            if (spec.is_real) {
                const float value =
                    has_stats ? ReadRealStat(net, stats_slot, spec) : 0.0f;
                writer.set_real(writer.json, path, value);
                real_totals[team][real_index++] += value;
            } else {
                const std::int64_t value =
                    has_stats ? ReadIntegerStat(net, stats_slot, spec) : 0;
                writer.set_integer(writer.json, path, value);
                integer_totals[team][integer_index++] += value;
            }
        }
    }

    for (std::uint16_t team = 0; team < 3; ++team) {
        std::size_t integer_index = 0;
        std::size_t real_index = 0;
        for (const StatSpec& spec : kStats) {
            char path[128]{};
            FormatTeamPath(path, team, spec.json_name);
            if (spec.is_real) {
                const float total = real_totals[team][real_index++];
                if (spec.team_total) {
                    writer.set_real(writer.json, path, total);
                }
            } else {
                const std::int64_t total =
                    integer_totals[team][integer_index++];
                if (spec.team_total) {
                    writer.set_integer(writer.json, path, total);
                }
            }
        }
    }

    return result;
}

}  // namespace echo_session_stats
