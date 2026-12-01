#include "RimeUserDataBridge.h"

#include <rime_api.h>
#include <rime_levers_api.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

namespace {

namespace fs = std::filesystem;
constexpr char dictionary[] = "rime_ice";
constexpr char store[] = "rime_ice.userdb";

struct RimeSession {
    rime_api_t *api = rime_get_api();
    bool initialized = false;

    rime_levers_api_t *start(const char *shared, const char *root) {
        if (!api || !api->initialize || !api->finalize || !api->find_module) {
            return nullptr;
        }
        RIME_STRUCT(RimeTraits, traits);
        traits.shared_data_dir = shared;
        traits.user_data_dir = root;
        api->initialize(&traits);
        initialized = true;
        auto *module = api->find_module("levers");
        return module && module->get_api
                   ? reinterpret_cast<rime_levers_api_t *>(module->get_api())
                   : nullptr;
    }

    ~RimeSession() {
        if (initialized) {
            api->finalize();
        }
    }
};

struct DictionaryExport {
    fs::path path;
    std::vector<std::string> keys;
    bool present = false;
};

bool readKeys(DictionaryExport &output, int count) {
    std::ifstream input(output.path);
    std::string row;
    while (std::getline(input, row)) {
        if (row.empty() || row.front() == '#') {
            continue;
        }
        const auto first = row.find('\t');
        const auto second = first == std::string::npos
                                ? std::string::npos
                                : row.find('\t', first + 1);
        if (first == 0 || second == std::string::npos || second == first + 1) {
            return false;
        }
        output.keys.push_back(row.substr(0, second));
    }
    if (input.bad() || !input.eof() ||
        output.keys.size() != static_cast<size_t>(count)) {
        return false;
    }
    std::sort(output.keys.begin(), output.keys.end());
    return std::adjacent_find(output.keys.begin(), output.keys.end()) ==
           output.keys.end();
}

bool exportDictionary(const char *shared, const fs::path &root,
                      DictionaryExport &output) {
    std::error_code error;
    const auto userdb = root / store;
    output.present = fs::exists(userdb, error);
    if (error || !output.present) {
        return !error;
    }
    if (!fs::is_regular_file(userdb / "CURRENT", error) || error) {
        return false;
    }
    RimeSession session;
    const auto root_path = root.string();
    auto *levers = session.start(shared, root_path.c_str());
    if (!levers || !levers->user_dict_iterator_init ||
        !levers->user_dict_iterator_destroy || !levers->next_user_dict ||
        !levers->export_user_dict) {
        return false;
    }
    RimeUserDictIterator iterator{};
    if (!levers->user_dict_iterator_init(&iterator)) {
        return false;
    }
    bool found = false;
    while (const char *name = levers->next_user_dict(&iterator)) {
        if (dictionary == std::string(name)) {
            found = true;
            break;
        }
    }
    levers->user_dict_iterator_destroy(&iterator);
    if (!found) {
        return false;
    }
    const int count =
        levers->export_user_dict(dictionary, output.path.string().c_str());
    return count >= 0 && readKeys(output, count);
}

bool spotCheck(const DictionaryExport &input, const DictionaryExport &merged) {
    const auto &keys = input.keys;
    return keys.empty() ||
           (std::binary_search(merged.keys.begin(), merged.keys.end(),
                               keys.front()) &&
            std::binary_search(merged.keys.begin(), merged.keys.end(),
                               keys[keys.size() / 2]) &&
            std::binary_search(merged.keys.begin(), merged.keys.end(),
                               keys.back()));
}

} // namespace

extern "C" bool tinypy_rime_merge_user_data(
    const char *shared_data_dir, const char *source_user_data_dir,
    const char *destination_user_data_dir, const char *work_dir) {
    if (!shared_data_dir || !source_user_data_dir ||
        !destination_user_data_dir || !work_dir) {
        return false;
    }
    try {
        const fs::path source(source_user_data_dir);
        const fs::path destination(destination_user_data_dir);
        const fs::path work(work_dir);
        if (!fs::is_directory(shared_data_dir) || !fs::is_directory(source) ||
            !fs::is_directory(destination) ||
            fs::equivalent(source, destination) || source.filename() == store ||
            destination.filename() == store) {
            return false;
        }
        fs::create_directories(work);
        DictionaryExport source_export{work / "source.txt"};
        DictionaryExport destination_export{work / "destination.txt"};
        if (!exportDictionary(shared_data_dir, source, source_export) ||
            !exportDictionary(shared_data_dir, destination,
                              destination_export) ||
            (!source_export.present && !destination_export.present)) {
            return false;
        }
        if (!destination_export.present) {
            fs::copy(source / store, destination / store,
                     fs::copy_options::recursive);
        } else if (source_export.present) {
            RimeSession session;
            auto *levers =
                session.start(shared_data_dir, destination_user_data_dir);
            if (!levers || !levers->import_user_dict ||
                levers->import_user_dict(
                    dictionary, source_export.path.string().c_str()) < 0) {
                return false;
            }
        }
        DictionaryExport merged{work / "merged.txt"};
        if (!exportDictionary(shared_data_dir, destination, merged) ||
            !merged.present || !spotCheck(source_export, merged) ||
            !spotCheck(destination_export, merged)) {
            return false;
        }
        std::vector<std::string> expected;
        std::set_union(source_export.keys.begin(), source_export.keys.end(),
                       destination_export.keys.begin(),
                       destination_export.keys.end(),
                       std::back_inserter(expected));
        return merged.keys == expected;
    } catch (...) {
        return false;
    }
}
