#include <rime_api.h>
#include <rime_levers_api.h>

#include <filesystem>
#include <fstream>
#include <string>

namespace {
namespace fs = std::filesystem;
constexpr char snapshot[] = "rime_ice.userdb.txt";

struct Finish {
    rime_api_t *api;
    ~Finish() { api->finalize(); }
};

bool validSnapshot(const fs::path &path) {
    if (!fs::is_regular_file(path) || fs::is_symlink(path) ||
        fs::file_size(path) > 8 * 1024 * 1024) {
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
    try {
        const fs::path base(root);
        const auto queue = base / ".tinypy-sync";
        auto *api = rime_get_api();
        if (!api || !api->initialize || !api->deployer_initialize ||
            !api->run_task || !api->find_module || !api->finalize ||
            !api->get_user_id || !api->get_user_data_sync_dir) {
            return false;
        }
        RIME_STRUCT(RimeTraits, traits);
        traits.shared_data_dir = shared;
        traits.user_data_dir = root;
        api->initialize(&traits);
        Finish finish{api};
        api->deployer_initialize(&traits);
        if (!api->run_task("installation_update")) {
            return false;
        }
        auto *module = api->find_module("levers");
        auto *levers =
            module && module->get_api
                ? reinterpret_cast<rime_levers_api_t *>(module->get_api())
                : nullptr;
        if (!levers || !levers->restore_user_dict ||
            !levers->backup_user_dict || !api->get_user_id()) {
            return false;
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
            return false;
        }
        const auto pending = queue / "pending";
        if (fs::exists(pending)) {
            for (const auto &peer : fs::directory_iterator(pending)) {
                const auto file = peer.path() / snapshot;
                if (peer.is_symlink() || !peer.is_directory() ||
                    !fs::exists(file)) {
                    continue;
                }
                if (peer.path().filename() != id) {
                    if (!validSnapshot(file) ||
                        !levers->restore_user_dict(file.string().c_str())) {
                        return false;
                    }
                }
                fs::remove(file);
            }
        }
        // The app only reads a completed backup when the device marker exists.
        fs::remove(queue / "device");
        if (fs::exists(base / "rime_ice.userdb")) {
            if (!levers->backup_user_dict("rime_ice") ||
                !validSnapshot(expected / snapshot)) {
                return false;
            }
        }
        std::ofstream device(queue / "device.tmp");
        device << id;
        device.close();
        if (!device) {
            return false;
        }
        fs::rename(queue / "device.tmp", queue / "device");
        fs::remove(queue / "requested");
        return true;
    } catch (...) {
        return false;
    }
}
