#include <rime_api.h>
#include <rime_levers_api.h>

#include <algorithm>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

namespace {
namespace fs = std::filesystem;
constexpr char snapshot[] = "rime_ice.userdb.txt";
constexpr char attemptsFile[] = "attempts";
constexpr char resultFile[] = "merge_result";
constexpr int kMaxAttempts = 2;
constexpr std::uintmax_t kMaxSnapshotBytes = 8 * 1024 * 1024;
constexpr std::uintmax_t kMaxMergeBytesPerStart = 4 * 1024 * 1024;
constexpr std::size_t kMaxPeersPerStart = 4;

struct Finish {
    rime_api_t *api;
    ~Finish() { api->finalize(); }
};

bool writeTextAtomic(const fs::path &path, const std::string &text) {
    std::error_code ec;
    fs::create_directories(path.parent_path(), ec);
    const auto tmp = path.parent_path() / (path.filename().string() + ".tmp");
    std::ofstream out(tmp, std::ios::binary | std::ios::trunc);
    out << text;
    out.flush();
    out.close();
    if (!out) {
        fs::remove(tmp, ec);
        return false;
    }
    fs::rename(tmp, path, ec);
    if (ec) {
        fs::remove(tmp, ec);
        return false;
    }
    return true;
}

int readAttempts(const fs::path &path) {
    std::error_code ec;
    if (!fs::is_regular_file(path, ec) || fs::is_symlink(path, ec)) {
        return 0;
    }
    std::ifstream in(path);
    int value = 0;
    if (!(in >> value) || value < 0) {
        return 0;
    }
    return value;
}

bool validSnapshot(const fs::path &path) {
    std::error_code ec;
    if (fs::is_symlink(path, ec) || ec || !fs::is_regular_file(path, ec) ||
        ec || fs::file_size(path, ec) > kMaxSnapshotBytes || ec) {
        return false;
    }
    std::ifstream stream(path);
    std::string line;
    if (!std::getline(stream, line) || line != "# Rime user dictionary") {
        return false;
    }
    // Restore selects the destination DB from untrusted metadata.
    bool named = false;
    while (std::getline(stream, line)) {
        if (line.find('\0') != std::string::npos ||
            line.find('\r') != std::string::npos) {
            return false;
        }
        if (line.find("db_name") != std::string::npos && line[0] == '#') {
            if (named || line != "#@/db_name\trime_ice") {
                return false;
            }
            named = true;
        }
    }
    return named && stream.eof() && !stream.bad();
}
} // namespace

// Called once before startKeyboardFcitx, under the migration coordinator.
// Never initialize or finalize the process-wide engine in the running app.
extern "C" bool tinypy_sync_snapshots(const char *shared, const char *root) {
    const fs::path base(root);
    const auto queue = base / ".tinypy-sync";
    const auto requested = queue / "requested";
    const auto attemptsPath = queue / attemptsFile;
    const auto resultPath = queue / resultFile;
    std::error_code ec;
    int attempt = 0;

    auto failAttempt = [&](const char *reason) {
        if (attempt >= kMaxAttempts) {
            writeTextAtomic(resultPath, "aborted\n");
            fs::remove(requested, ec);
            fs::remove(attemptsPath, ec);
        } else {
            writeTextAtomic(resultPath, std::string(reason) + "\n");
        }
        return false;
    };

    try {
        const int priorAttempts = readAttempts(attemptsPath);
        if (priorAttempts >= kMaxAttempts) {
            writeTextAtomic(resultPath, "aborted\n");
            fs::remove(requested, ec);
            fs::remove(attemptsPath, ec);
            return false;
        }
        attempt = priorAttempts + 1;
        if (!writeTextAtomic(attemptsPath, std::to_string(attempt) + "\n")) {
            return false;
        }

        auto *api = rime_get_api();
        if (!api || !api->initialize || !api->deployer_initialize ||
            !api->run_task || !api->find_module || !api->finalize ||
            !api->get_user_id || !api->get_user_data_sync_dir) {
            return failAttempt("failed");
        }
        RIME_STRUCT(RimeTraits, traits);
        traits.shared_data_dir = shared;
        traits.user_data_dir = root;
        api->initialize(&traits);
        Finish finish{api};
        api->deployer_initialize(&traits);
        if (!api->run_task("installation_update")) {
            return failAttempt("failed");
        }
        auto *module = api->find_module("levers");
        auto *levers =
            module && module->get_api
                ? reinterpret_cast<rime_levers_api_t *>(module->get_api())
                : nullptr;
        if (!levers || !levers->restore_user_dict ||
            !levers->backup_user_dict || !api->get_user_id()) {
            return failAttempt("failed");
        }
        const std::string id = api->get_user_id();
        char directory[4096] = {};
        api->get_user_data_sync_dir(directory, sizeof(directory));
        const auto expected = base / "sync" / id;
        if (id.empty() || id.size() > 64 || id == "unknown" || id[0] == '.' ||
            id.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRS"
                                 "TUVWXYZ0123456789._-") != std::string::npos ||
            fs::path(directory) != expected || fs::is_symlink(base / "sync") ||
            fs::is_symlink(expected) || fs::is_symlink(expected / snapshot)) {
            return failAttempt("failed");
        }

        bool deferred = false;
        const auto pending = queue / "pending";
        if (fs::exists(pending)) {
            std::vector<fs::path> peers;
            for (const auto &peer : fs::directory_iterator(pending)) {
                const auto file = peer.path() / snapshot;
                if (peer.is_symlink() || !peer.is_directory() ||
                    !fs::exists(file)) {
                    continue;
                }
                peers.push_back(peer.path());
            }
            std::sort(peers.begin(), peers.end());

            std::uintmax_t mergedBytes = 0;
            std::size_t mergedPeers = 0;
            for (const auto &peerPath : peers) {
                const auto file = peerPath / snapshot;
                if (peerPath.filename() == id) {
                    fs::remove(file, ec);
                    continue;
                }
                std::error_code sizeEc;
                const bool symlink = fs::is_symlink(file, sizeEc);
                const bool regular =
                    !sizeEc && !symlink && fs::is_regular_file(file, sizeEc);
                const std::uintmax_t fileSize =
                    regular ? fs::file_size(file, sizeEc) : 0;
                if (!regular || sizeEc || fileSize > kMaxSnapshotBytes) {
                    return failAttempt("failed");
                }
                if (fileSize > kMaxMergeBytesPerStart) {
                    if (mergedPeers > 0) {
                        deferred = true;
                        break;
                    }
                    if (!validSnapshot(file)) {
                        return failAttempt("failed");
                    }
                    writeTextAtomic(resultPath, "oversized\n");
                    fs::remove(requested, ec);
                    fs::remove(attemptsPath, ec);
                    return false;
                }
                if (mergedPeers >= kMaxPeersPerStart ||
                    mergedBytes + fileSize > kMaxMergeBytesPerStart) {
                    deferred = true;
                    break;
                }
                if (!validSnapshot(file) ||
                    !levers->restore_user_dict(file.string().c_str())) {
                    return failAttempt("failed");
                }
                fs::remove(file, ec);
                mergedBytes += fileSize;
                mergedPeers += 1;
            }
        }

        if (deferred) {
            fs::remove(attemptsPath, ec);
            writeTextAtomic(resultPath, "partial\n");
            return true;
        }

        // The app only reads a completed backup when the device marker exists.
        fs::remove(queue / "device", ec);
        if (fs::exists(base / "rime_ice.userdb")) {
            if (!levers->backup_user_dict("rime_ice") ||
                !validSnapshot(expected / snapshot)) {
                return failAttempt("failed");
            }
        }
        if (!writeTextAtomic(queue / "device", id)) {
            return failAttempt("failed");
        }
        fs::remove(requested, ec);
        fs::remove(attemptsPath, ec);
        writeTextAtomic(resultPath, "ok\n");
        return true;
    } catch (...) {
        return failAttempt("failed");
    }
}
