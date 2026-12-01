#include <rime_api.h>
#include <rime_levers_api.h>

#include <filesystem>
#include <string>
#include <vector>

namespace {

namespace fs = std::filesystem;

struct RimeSession {
    rime_api_t *api = nullptr;
    bool initialized = false;

    bool start(const char *shared_data_dir, const char *user_data_dir) {
        api = rime_get_api();
        if (!api || !api->setup || !api->initialize || !api->finalize) {
            return false;
        }

        RIME_STRUCT(RimeTraits, traits);
        traits.shared_data_dir = shared_data_dir;
        traits.user_data_dir = user_data_dir;
        traits.distribution_name = "TinyPY";
        traits.distribution_code_name = "tinypy-ios";
        traits.distribution_version = "2.0.4";
        // No app_name: RimeSetup initialises glog only when app_name is set, and glog
        // aborts the process if InitGoogleLogging runs twice. fcitx5-rime sets it up
        // for the keyboard right after this migration.
        api->setup(&traits);
        api->initialize(&traits);
        initialized = true;
        return true;
    }

    void finish() {
        if (initialized) {
            api->finalize();
            initialized = false;
        }
    }

    ~RimeSession() { finish(); }
};

rime_levers_api_t *getLeversApi(rime_api_t *api) {
    if (!api || !api->find_module) {
        return nullptr;
    }
    auto *module = api->find_module("levers");
    if (!module || !module->get_api) {
        return nullptr;
    }
    return reinterpret_cast<rime_levers_api_t *>(module->get_api());
}

bool exportUserDictionaries(rime_levers_api_t *levers, const fs::path &work_dir,
                            std::vector<fs::path> &exports) {
    if (!levers || !levers->user_dict_iterator_init ||
        !levers->user_dict_iterator_destroy || !levers->next_user_dict ||
        !levers->export_user_dict) {
        return false;
    }

    RimeUserDictIterator iterator{};
    if (!levers->user_dict_iterator_init(&iterator)) {
        return true;
    }
    bool success = true;
    while (const char *dict_name = levers->next_user_dict(&iterator)) {
        const fs::path export_path =
            work_dir / (std::string(".tinypy-userdict-") + dict_name + ".txt");
        if (levers->export_user_dict(dict_name, export_path.string().c_str()) < 0) {
            success = false;
            break;
        }
        exports.push_back(export_path);
    }
    levers->user_dict_iterator_destroy(&iterator);
    return success;
}

bool importUserDictionaries(rime_levers_api_t *levers,
                            const std::vector<fs::path> &exports) {
    if (!levers || !levers->import_user_dict) {
        return false;
    }
    for (const auto &export_path : exports) {
        const std::string filename = export_path.filename().string();
        constexpr char prefix[] = ".tinypy-userdict-";
        constexpr char suffix[] = ".txt";
        if (filename.size() <= sizeof(prefix) - 1 + sizeof(suffix) - 1 ||
            filename.rfind(prefix, 0) != 0 ||
            filename.compare(filename.size() - (sizeof(suffix) - 1),
                             sizeof(suffix) - 1, suffix) != 0) {
            return false;
        }
        const auto begin = sizeof(prefix) - 1;
        const auto length = filename.size() - begin - (sizeof(suffix) - 1);
        const std::string dict_name = filename.substr(begin, length);
        if (levers->import_user_dict(dict_name.c_str(), export_path.string().c_str()) <
            0) {
            return false;
        }
    }
    return true;
}

} // namespace

extern "C" bool tinypy_rime_merge_user_data(const char *shared_data_dir,
                                              const char *source_user_data_dir,
                                              const char *destination_user_data_dir,
                                              const char *work_dir) {
    if (!shared_data_dir || !source_user_data_dir || !destination_user_data_dir ||
        !work_dir) {
        return false;
    }

    std::error_code error;
    const fs::path source(source_user_data_dir);
    const fs::path destination(destination_user_data_dir);
    const fs::path work(work_dir);
    if (!fs::exists(source, error) || error) {
        return true;
    }
    fs::create_directories(destination, error);
    if (error) {
        return false;
    }
    fs::create_directories(work, error);
    if (error) {
        return false;
    }

    RimeSession source_session;
    if (!source_session.start(shared_data_dir, source_user_data_dir)) {
        return false;
    }
    auto *source_levers = getLeversApi(source_session.api);
    std::vector<fs::path> exports;
    const bool exported = exportUserDictionaries(source_levers, work, exports);
    source_session.finish();
    if (!exported) {
        return false;
    }

    RimeSession destination_session;
    if (!destination_session.start(shared_data_dir, destination_user_data_dir)) {
        return false;
    }
    auto *destination_levers = getLeversApi(destination_session.api);
    const bool imported = importUserDictionaries(destination_levers, exports);
    destination_session.finish();

    for (const auto &export_path : exports) {
        fs::remove(export_path, error);
        error.clear();
    }
    return imported;
}
