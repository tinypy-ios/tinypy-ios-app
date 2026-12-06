#include "../fcitx5/src/lib/fcitx/addonmanager.h"
#include "common.h"
#include "nativestreambuf.h"
#include "runtime-api.h"
#include "util.h"
#include <fcitx-utils/i18n.h>
#include <fcitx/inputmethodmanager.h>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <nlohmann/json.hpp>
#include <rime_api.h>
#if defined(__APPLE__)
#include <os/log.h>
#endif
#include <sstream>
#include <thread>

void startFcitx(const char *appBundlePath, const char *xdgDataDirs,
                const char *appGroupPath) {
    if (instance) {
        return;
    }
    setupFcitx(appBundlePath, xdgDataDirs, appGroupPath, true);
}

void setInputMethods(const char *s) {
    std::string json = s;
    dispatcher->schedule([=] {
        auto &imMgr = instance->inputMethodManager();
        auto group = imMgr.currentGroup();
        auto &imList = group.inputMethodList();
        imList.clear();
        auto j = nlohmann::json::parse(json);
        for (const auto &im : j) {
            imList.emplace_back(im.get<std::string>());
        }
        imMgr.setGroup(group);
        imMgr.save();
    });
}

std::string getAllInputMethods() {
    return with_fcitx([] {
        auto j = nlohmann::json::array();
        auto &imMgr = instance->inputMethodManager();
        imMgr.foreachEntries([&j](const fcitx::InputMethodEntry &entry) {
            j.push_back(jsonDescribeIm(&entry));
            return true;
        });
        return j.dump();
    });
}

namespace fs = std::filesystem;

namespace {

constexpr char tinyPyDataVersionFile[] = ".tinypy-data-version";

std::string readTextFile(const fs::path &path) {
    std::ifstream file(path);
    std::string value;
    std::getline(file, value);
    return value;
}

void prepareTinyPyRimeData(const char *xdgDataDirs, const char *appGroupPath) {
    fs::path bundledMarker;
    std::stringstream directories(xdgDataDirs ? xdgDataDirs : "");
    std::string directory;
    while (std::getline(directories, directory, ':')) {
        std::error_code error;
        auto candidate =
            fs::path(directory) / "rime-data" / tinyPyDataVersionFile;
        if (fs::is_regular_file(candidate, error)) {
            bundledMarker = candidate;
            break;
        }
    }
    if (bundledMarker.empty()) {
        return;
    }

    const auto bundledVersion = readTextFile(bundledMarker);
    if (bundledVersion.empty()) {
        return;
    }
    const fs::path userRime = fs::path(appGroupPath) / "data" / "rime";
    const auto userMarker = userRime / tinyPyDataVersionFile;
    if (readTextFile(userMarker) == bundledVersion) {
        return;
    }

    std::error_code error;
    fs::remove_all(userRime / "build", error);
    if (error) {
        FCITX_WARN() << "Unable to replace stale TinyPY RIME build: "
                     << error.message();
        return;
    }
    fs::create_directories(userRime, error);
    if (error) {
        FCITX_WARN() << "Unable to create TinyPY RIME user directory: "
                     << error.message();
        return;
    }

    const auto temporaryMarker = userMarker.string() + ".tmp";
    {
        std::ofstream file(temporaryMarker, std::ios::trunc);
        if (!file) {
            FCITX_WARN() << "Unable to record TinyPY RIME data version";
            return;
        }
        file << bundledVersion << '\n';
    }
    fs::rename(temporaryMarker, userMarker, error);
    if (error) {
        fs::remove(userMarker, error);
        error.clear();
        fs::rename(temporaryMarker, userMarker, error);
    }
    if (error) {
        FCITX_WARN() << "Unable to install TinyPY RIME data version: "
                     << error.message();
    }
}

} // namespace

FCITX_DEFINE_STATIC_ADDON_REGISTRY(getStaticAddon)

std::unique_ptr<fcitx::Instance> instance;
std::unique_ptr<fcitx::EventDispatcher> dispatcher;

static native_streambuf log_streambuf;
static std::ostream stream(&log_streambuf);

static std::thread fcitx_thread;

void setupLog() {
    fcitx::Log::setLogStream(stream);
    fcitx::Log::setLogRule("*=5,notimedate");
}

void setupEnv(const char *appBundlePath, const std::string &xdgDataDirs,
              const char *appGroupPath, bool isMainApp) {
    setenv("F5I_ENV", isMainApp ? "main" : "keyboard", 1);

    fs::path appBundle = appBundlePath;
    std::string xdg_data_dirs = appBundle / "share";
    // For app it's app share plus all keyboards' share, and for keyboard it's
    // app share plus its own share.
    xdg_data_dirs += ":" + xdgDataDirs;
    std::string libime_model_dirs =
        appBundle / "PlugIns/Chinese.appex/lib/libime";
    setenv("XDG_DATA_DIRS", xdg_data_dirs.c_str(), 1);
    setenv("LIBIME_MODEL_DIRS", libime_model_dirs.c_str(), 1);

    fs::path group = appGroupPath;
    std::string xdg_data_home = group / "data";
    std::string fcitx_config_home = group / "config";
    setenv("XDG_DATA_HOME", xdg_data_home.c_str(), 1);
    // Don't overwrite since appium test will set them.
    // By default FCITX_DATA_HOME is XDG_DATA_HOME/fcitx5. Flatten it like f5a.
    setenv("FCITX_DATA_HOME", xdg_data_home.c_str(), 0);
    // By default FCITX_CONFIG_HOME is XDG_CONFIG_HOME/fcitx5. Move it from
    // ~/.config/fcitx5 to appGroupPath/config.
    setenv("FCITX_CONFIG_HOME", fcitx_config_home.c_str(), 0);
    fs::path sharedRime = fs::path(xdgDataDirs) / "rime-data";
    fs::path grammar;
    bool grammarPresent = false;
    try {
        for (const auto &entry : fs::directory_iterator(sharedRime)) {
            if (entry.path().extension() == ".gram") {
                grammar = entry.path();
                grammarPresent = fs::is_regular_file(grammar);
                break;
            }
        }
    } catch (const std::exception &) {
    }
    FCITX_INFO() << "TinyPY shared RIME grammar path=" << grammar
                 << " present=" << (grammarPresent ? 1 : 0);
    prepareTinyPyRimeData(xdg_data_dirs.c_str(), appGroupPath);
}

// Collect all share/locale/*/LC_MESSAGES/*.mo
std::set<std::string> getAllDomains(const fs::path &localedir) {
    std::set<std::string> ret;
    try {
        for (const auto &entry : fs::directory_iterator(localedir)) {
            if (!entry.is_directory()) {
                continue;
            }
            fs::path lcMessagesPath = entry.path() / "LC_MESSAGES";
            try {
                for (const auto &file :
                     fs::directory_iterator(lcMessagesPath)) {
                    if (file.path().extension() == ".mo") {
                        ret.insert(file.path().stem());
                    }
                }
            } catch (const std::exception &e) {
                // LC_MESSAGES not exist.
            }
        }
    } catch (const std::exception &e) {
        // localedir not exist.
    }
    return ret;
}

// Must be executed before creating fcitx instance, i.e. loading addons, because
// addons register compile-time domain path, and only 1st call of registerDomain
// counts. The .mo files must exist.
void setupI18N(const char *appBundlePath) {
    fs::path bundle = appBundlePath;
    fs::path localedir = bundle / "share" / "locale";
    for (const auto &domain : getAllDomains(localedir)) {
        fcitx::registerDomain(domain.c_str(), localedir);
    }
}

void writeTinyPyGrammarStatus(const std::string &xdgDataDirs,
                              const char *appGroupPath) {
    fs::path grammar;
    std::stringstream directories(xdgDataDirs);
    std::string directory;
    while (std::getline(directories, directory, ':')) {
        std::error_code error;
        const fs::path sharedRime = fs::path(directory) / "rime-data";
        if (!fs::is_directory(sharedRime, error)) {
            continue;
        }
        for (const auto &entry : fs::directory_iterator(sharedRime, error)) {
            if (error || entry.path().extension() != ".gram") {
                continue;
            }
            if (fs::is_regular_file(entry.path(), error)) {
                grammar = entry.path();
                break;
            }
        }
        if (!grammar.empty()) {
            break;
        }
    }

    bool octagramModule = false;
    if (auto *api = rime_get_api(); api && api->find_module) {
        octagramModule = api->find_module("octagram") != nullptr;
    }

    std::uintmax_t grammarBytes = 0;
    if (!grammar.empty()) {
        std::error_code error;
        grammarBytes = fs::file_size(grammar, error);
        if (error) {
            grammarBytes = 0;
        }
    }
    const auto language = grammar.empty() ? std::string() : grammar.stem().string();
    nlohmann::json status = {
        {"octagram_module", octagramModule},
        {"gram_path", grammar.empty() ? nlohmann::json(nullptr)
                                       : nlohmann::json(grammar.string())},
        {"gram_bytes", grammarBytes},
        {"language", language},
    };

    const fs::path statusPath = fs::path(appGroupPath) / "data" / "rime" /
                                "tinypy-grammar-status.json";
    std::error_code error;
    fs::create_directories(statusPath.parent_path(), error);
    if (!error) {
        const fs::path temporary = statusPath.string() + ".tmp";
        std::ofstream output(temporary, std::ios::trunc);
        if (output) {
            output << status.dump() << '\n';
            output.close();
            fs::rename(temporary, statusPath, error);
            if (error) {
                fs::remove(statusPath, error);
                error.clear();
                fs::rename(temporary, statusPath, error);
            }
        }
    }
#if defined(__APPLE__)
    const std::string message = "TinyPY grammar status " + status.dump();
    os_log(OS_LOG_DEFAULT, "%{public}s", message.c_str());
#endif
}

void setupFcitx(const char *appBundlePath, const char *xdgDataDirs,
                const char *appGroupPath, bool isMainApp) {
    setupLog();
    setupEnv(appBundlePath, xdgDataDirs, appGroupPath, isMainApp);
    setupI18N(appBundlePath);

    instance = std::make_unique<fcitx::Instance>(0, nullptr);
    instance->setInputMethodMode(fcitx::InputMethodMode::OnScreenKeyboard);
    instance->setVirtualKeyboardAutoShow(true);
    instance->setVirtualKeyboardAutoHide(true);
    auto &addonMgr = instance->addonManager();
    addonMgr.registerDefaultLoader(&getStaticAddon());
    instance->initialize();
    writeTinyPyGrammarStatus(xdgDataDirs, appGroupPath);
    dispatcher = std::make_unique<fcitx::EventDispatcher>();
    dispatcher->attach(&instance->eventLoop());
    fcitx_thread = std::thread([] { instance->eventLoop().exec(); });
}

void setLocale(const char *locale) {
    std::string val = locale;
    val += ":C";
    // For config items.
    setenv("LANGUAGE", val.c_str(), 1);
    // For addon names.
    setenv("FCITX_LOCALE", val.c_str(), 1);
}
