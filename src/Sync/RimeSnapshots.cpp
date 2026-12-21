#include <rime_api.h>
#include <rime_levers_api.h>

#include <algorithm>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <map>
#include <sstream>
#include <string>
#include <vector>

namespace {
namespace fs = std::filesystem;
constexpr char snapshot[] = "rime_ice.userdb.txt";
constexpr char attemptsFile[] = "attempts";
constexpr char resultFile[] = "merge_result";
constexpr char peerResultsFile[] = "peer_results";
constexpr char quarantineDir[] = "quarantine";
constexpr int kMaxAttempts = 2;
constexpr std::uintmax_t kMaxSnapshotBytes = 4 * 1024 * 1024;
constexpr std::uintmax_t kMaxLocalSnapshotBytes = 8 * 1024 * 1024;
constexpr std::uintmax_t kMaxMergeBytesPerStart = 4 * 1024 * 1024;
constexpr std::size_t kMaxPeersPerStart = 4;

struct Finish {
    rime_api_t *api;
    ~Finish() { api->finalize(); }
};

bool validDeviceId(const std::string &id) {
    return !id.empty() && id.size() <= 64 && id != "unknown" && id[0] != '.' &&
           id.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRS"
                                "TUVWXYZ0123456789._-") == std::string::npos;
}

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

std::string fileFingerprint(const fs::path &path) {
    std::error_code ec;
    if (fs::is_symlink(path, ec) || ec || !fs::is_regular_file(path, ec) ||
        ec) {
        return {};
    }
    const auto size = fs::file_size(path, ec);
    if (ec || size > kMaxSnapshotBytes) {
        return {};
    }
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        return {};
    }
    std::uint64_t hash = 14695981039346656037ULL;
    char buf[16384];
    while (in.read(buf, sizeof(buf)) || in.gcount() > 0) {
        const auto count = in.gcount();
        for (std::streamsize i = 0; i < count; ++i) {
            hash ^= static_cast<unsigned char>(buf[i]);
            hash *= 1099511628211ULL;
        }
    }
    if (in.bad()) {
        return {};
    }
    std::ostringstream out;
    out << size << ':' << std::hex << hash;
    return out.str();
}

int readPeerAttempts(const fs::path &path, const std::string &fingerprint) {
    std::error_code ec;
    if (!fs::is_regular_file(path, ec) || fs::is_symlink(path, ec)) {
        return 0;
    }
    std::ifstream in(path);
    int value = 0;
    if (!(in >> value) || value < 0) {
        return 0;
    }
    std::string saved;
    if (in >> saved) {
        if (!fingerprint.empty() && saved != fingerprint) {
            return 0;
        }
    }
    return value;
}

bool writePeerAttempts(const fs::path &path, int value,
                       const std::string &fingerprint) {
    std::string text = std::to_string(value);
    if (!fingerprint.empty()) {
        text += ' ';
        text += fingerprint;
    }
    text += '\n';
    return writeTextAtomic(path, text);
}

std::map<std::string, std::string> readPeerResults(const fs::path &path) {
    std::map<std::string, std::string> results;
    std::error_code ec;
    if (!fs::is_regular_file(path, ec) || fs::is_symlink(path, ec)) {
        return results;
    }
    std::ifstream in(path);
    std::string line;
    while (std::getline(in, line)) {
        const auto tab = line.find('\t');
        if (tab == std::string::npos || tab == 0 || tab + 1 >= line.size()) {
            continue;
        }
        const auto peer = line.substr(0, tab);
        const auto status = line.substr(tab + 1);
        if (validDeviceId(peer)) {
            results[peer] = status;
        }
    }
    return results;
}

bool writePeerResults(const fs::path &path,
                      const std::map<std::string, std::string> &results) {
    std::string text;
    for (const auto &entry : results) {
        text += entry.first;
        text += '\t';
        text += entry.second;
        text += '\n';
    }
    return writeTextAtomic(path, text);
}

bool quarantinePeer(const fs::path &queue, const fs::path &peerPath,
                    const fs::path &file, std::error_code &ec) {
    const auto qRoot = queue / quarantineDir;
    const auto destDir = qRoot / peerPath.filename();
    const auto dest = destDir / snapshot;
    if (fs::is_symlink(qRoot, ec) || fs::is_symlink(destDir, ec)) {
        return false;
    }
    ec.clear();
    fs::create_directories(destDir, ec);
    if (ec) {
        return false;
    }
    fs::remove(dest, ec);
    ec.clear();
    fs::rename(file, dest, ec);
    if (ec) {
        std::error_code symEc;
        if (!fs::is_symlink(file, symEc) && !symEc) {
            ec.clear();
            fs::copy_file(file, dest, fs::copy_options::overwrite_existing, ec);
            if (!ec) {
                fs::remove(file, ec);
            }
        }
    }
    std::error_code cleanEc;
    fs::remove(peerPath / attemptsFile, cleanEc);
    return !ec;
}

bool validSnapshot(const fs::path &path,
                   std::uintmax_t maxBytes = kMaxSnapshotBytes) {
    std::error_code ec;
    if (fs::is_symlink(path, ec) || ec || !fs::is_regular_file(path, ec) ||
        ec || fs::file_size(path, ec) > maxBytes || ec) {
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
    const auto peerResultsPath = queue / peerResultsFile;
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
        if (!validDeviceId(id) || fs::path(directory) != expected ||
            fs::is_symlink(base / "sync") || fs::is_symlink(expected) ||
            fs::is_symlink(expected / snapshot)) {
            return failAttempt("failed");
        }

        // Engine init succeeded; per-peer attempt files now isolate peer
        // crashes.
        fs::remove(attemptsPath, ec);

        auto peerResults = readPeerResults(peerResultsPath);
        bool deferred = false;
        bool peerRetryPending = false;
        bool hadOversized = false;
        bool hadQuarantinedFailed = false;
        std::uintmax_t mergedBytes = 0;
        std::size_t mergedPeers = 0;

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

            for (const auto &peerPath : peers) {
                const auto file = peerPath / snapshot;
                const std::string peerId = peerPath.filename().string();
                const auto peerAttemptsPath = peerPath / attemptsFile;
                if (peerId == id) {
                    fs::remove(file, ec);
                    fs::remove(peerAttemptsPath, ec);
                    continue;
                }
                if (!validDeviceId(peerId)) {
                    continue;
                }

                std::error_code sizeEc;
                const bool symlink = fs::is_symlink(file, sizeEc);
                const bool regular =
                    !sizeEc && !symlink && fs::is_regular_file(file, sizeEc);
                const std::uintmax_t fileSize =
                    regular ? fs::file_size(file, sizeEc) : 0;
                if (!regular || sizeEc) {
                    if (symlink) {
                        fs::remove(file, ec);
                        fs::remove(peerAttemptsPath, ec);
                    } else {
                        quarantinePeer(queue, peerPath, file, ec);
                    }
                    peerResults[peerId] = "failed";
                    hadQuarantinedFailed = true;
                    continue;
                }
                if (fileSize > kMaxMergeBytesPerStart) {
                    quarantinePeer(queue, peerPath, file, ec);
                    peerResults[peerId] = "oversized";
                    hadOversized = true;
                    continue;
                }

                const std::string fingerprint = fileFingerprint(file);
                const int priorPeerAttempts =
                    readPeerAttempts(peerAttemptsPath, fingerprint);
                if (priorPeerAttempts >= kMaxAttempts) {
                    quarantinePeer(queue, peerPath, file, ec);
                    peerResults[peerId] = "failed";
                    hadQuarantinedFailed = true;
                    continue;
                }

                if (mergedPeers >= kMaxPeersPerStart ||
                    mergedBytes + fileSize > kMaxMergeBytesPerStart) {
                    deferred = true;
                    break;
                }

                const int peerAttempt = priorPeerAttempts + 1;
                if (!writePeerAttempts(peerAttemptsPath, peerAttempt,
                                       fingerprint)) {
                    peerResults[peerId] = "retry";
                    peerRetryPending = true;
                    continue;
                }

                if (!validSnapshot(file) ||
                    !levers->restore_user_dict(file.string().c_str())) {
                    if (peerAttempt >= kMaxAttempts) {
                        quarantinePeer(queue, peerPath, file, ec);
                        peerResults[peerId] = "failed";
                        hadQuarantinedFailed = true;
                    } else {
                        peerResults[peerId] = "retry";
                        peerRetryPending = true;
                    }
                    continue;
                }

                fs::remove(file, ec);
                fs::remove(peerAttemptsPath, ec);
                {
                    std::error_code cleanEc;
                    const auto oldQuarantine = queue / quarantineDir / peerId;
                    fs::remove(oldQuarantine / snapshot, cleanEc);
                    if (fs::is_empty(oldQuarantine, cleanEc) && !cleanEc) {
                        fs::remove(oldQuarantine, cleanEc);
                    }
                }
                peerResults[peerId] = "ok";
                mergedBytes += fileSize;
                mergedPeers += 1;
            }
        }

        if (!peerResults.empty()) {
            writePeerResults(peerResultsPath, peerResults);
        }

        if (deferred) {
            fs::remove(attemptsPath, ec);
            writeTextAtomic(resultPath, "partial\n");
            return true;
        }

        // The app only reads a completed backup when the device marker exists.
        if (mergedPeers > 0 || !peerRetryPending) {
            if (!writeTextAtomic(attemptsPath,
                                 std::to_string(attempt) + "\n")) {
                return false;
            }
            fs::remove(queue / "device", ec);
            if (fs::exists(base / "rime_ice.userdb")) {
                if (!levers->backup_user_dict("rime_ice") ||
                    !validSnapshot(expected / snapshot,
                                   kMaxLocalSnapshotBytes)) {
                    return failAttempt("failed");
                }
            }
            if (!writeTextAtomic(queue / "device", id)) {
                return failAttempt("failed");
            }
            fs::remove(attemptsPath, ec);
        }

        if (peerRetryPending) {
            writeTextAtomic(resultPath,
                            mergedPeers > 0 ? "partial\n" : "failed\n");
            return false;
        }

        fs::remove(requested, ec);
        fs::remove(attemptsPath, ec);
        if (!hadOversized && !hadQuarantinedFailed) {
            writeTextAtomic(resultPath, "ok\n");
            return true;
        }
        if (hadOversized && !hadQuarantinedFailed && mergedPeers == 0) {
            writeTextAtomic(resultPath, "oversized\n");
            return false;
        }
        if (hadQuarantinedFailed && !hadOversized && mergedPeers == 0) {
            writeTextAtomic(resultPath, "aborted\n");
            return false;
        }
        writeTextAtomic(resultPath, "quarantined\n");
        return false;
    } catch (...) {
        return failAttempt("failed");
    }
}
