#include "common.h"
#include "runtime-api.h"
#include "util.h"

#include "../iosfrontend/iosfrontend.h"
#include "keycode.h"

#include <fcitx/inputmethodmanager.h>
#include <quickphrase_public.h>
#include <unicode_public.h>

namespace {
fcitx::IosFrontend *frontend;
} // namespace

void startKeyboardFcitx(const char *appBundlePath, const char *xdgDataDirs,
                        const char *appGroupPath) {
    if (instance) {
        return;
    }
    setupFcitx(appBundlePath, xdgDataDirs, appGroupPath, false);
    auto &addonMgr = instance->addonManager();
    frontend =
        dynamic_cast<fcitx::IosFrontend *>(addonMgr.addon("iosfrontend"));
}

void focusIn(const char *p, const char *d) {
    std::string program = p, documentIdentifier = d;
    dispatcher->schedule(
        [=] { frontend->focusIn(program, documentIdentifier); });
}

void focusOut(const char *p, const char *d) {
    std::string program = p, documentIdentifier = d;
    dispatcher->schedule(
        [=] { frontend->focusOut(program, documentIdentifier); });
}

void destroyInputContext(const char *p, void (*done)(void *), void *context) {
    std::string program = p;
    dispatcher->schedule([=] {
        frontend->destroyInputContext(program);
        done(context);
    });
}

void processKey(const char *p, const char *d, const char *k, const char *c,
                unsigned int modifiers, const char *text, unsigned int cursor,
                unsigned int anchor, bool reset) {
    std::string program = p, documentIdentifier = d, key = k, code = c,
                surroundingText = text;
    if (documentIdentifier.empty()) {
        return;
    }
    dispatcher->schedule([=] {
        bool accepted = frontend->keyEvent(
            program, documentIdentifier,
            fcitx::js_key_to_fcitx_key(
                key, code, modifiers | 1U << 29 /* KeyState::Virtual */),
            false, surroundingText, cursor, anchor, reset);
        if (!accepted) {
            frontend->forwardKey(program, documentIdentifier, key, code);
        }
    });
}

void forwardQueuedKey(const char *p, const char *d, const char *k,
                      const char *c) {
    std::string program = p, documentIdentifier = d, key = k, code = c;
    if (documentIdentifier.empty()) {
        return;
    }
    dispatcher->schedule([=] {
        auto *ic = frontend->inputContext(program, documentIdentifier);
        if (!ic || !ic->hasFocus()) {
            return;
        }
        frontend->resetInput(program, documentIdentifier);
        frontend->forwardKey(program, documentIdentifier, key, code);
    });
}

void finishQueuedReplay(const char *p, uint64_t replayID) {
    std::string program = p;
    dispatcher->schedule(
        [=] { frontend->finishQueuedReplay(program, replayID); });
}

void resetInput(const char *p, const char *d) {
    std::string program = p, documentIdentifier = d;
    dispatcher->schedule(
        [=] { frontend->resetInput(program, documentIdentifier); });
}

void clearPredictions(const char *p, const char *d) {
    std::string program = p, documentIdentifier = d;
    dispatcher->schedule(
        [=] { frontend->clearPredictions(program, documentIdentifier); });
}

void triggerUnicode(const char *p, const char *d) {
    std::string program = p, documentIdentifier = d;
    dispatcher->schedule([=] {
        auto *unicode = instance->addonManager().addon("unicode");
        if (!unicode) {
            return;
        }
        auto *ic = frontend->inputContext(program, documentIdentifier);
        if (!ic) {
            return;
        }
        unicode->call<fcitx::IUnicode::trigger>(ic);
    });
}

void triggerQuickPhrase(const char *p, const char *d) {
    std::string program = p, documentIdentifier = d;
    dispatcher->schedule([=] {
        auto *quickphrase = instance->addonManager().addon("quickphrase");
        if (!quickphrase) {
            return;
        }
        auto *ic = frontend->inputContext(program, documentIdentifier);
        if (!ic) {
            return;
        }
        quickphrase->call<fcitx::IQuickPhrase::trigger>(ic, "", "", "", "",
                                                        fcitx::Key());
    });
}

bool isClipboardMonitoringEnabled() {
    return with_fcitx([] { return frontend->monitorPasteboard(); });
}

void setClipboardMonitoringEnabled(bool enabled) {
    dispatcher->schedule([=] { frontend->setMonitorPasteboard(enabled); });
}

bool isClipboardReturnAfterPasteEnabled() {
    return with_fcitx([] { return frontend->returnAfterPaste(); });
}

bool isClipboardMaskSensitiveEnabled() {
    return with_fcitx([] { return frontend->maskSensitive(); });
}

bool isClipboardSuggestionEnabled() {
    return with_fcitx([] { return frontend->showClipboardSuggestions(); });
}

int getClipboardSuggestionTimeout() {
    return with_fcitx([] { return frontend->clipboardSuggestionTimeout(); });
}

std::string filterClipboardEntry(const char *text) {
    std::string clipboardText = text;
    return with_fcitx([clipboardText] {
        return frontend->filterClipboardEntry(clipboardText);
    });
}

const char *filterClipboardEntryCString(const char *text) {
    // Swift copies the result at once; the next call on this thread reuses it.
    thread_local std::string filtered;
    filtered = filterClipboardEntry(text);
    return filtered.c_str();
}

void reload() {
    dispatcher->schedule([] {
        instance->reloadConfig();
        instance->refresh();
        auto &addonManager = instance->addonManager();
        for (const auto category :
             {fcitx::AddonCategory::InputMethod, fcitx::AddonCategory::Frontend,
              fcitx::AddonCategory::Loader, fcitx::AddonCategory::Module,
              fcitx::AddonCategory::UI}) {
            const auto names = addonManager.addonNames(category);
            for (const auto &name : names) {
                instance->reloadAddonConfig(name);
            }
        }
        // Changing wbx's config needs this to reload table/wbx.conf.
        instance->inputMethodManager().reset();
        instance->inputMethodManager().load();
    });
}

void toggle() {
    dispatcher->schedule([] { instance->toggle(); });
}

void setCurrentInputMethod(const char *im) {
    std::string inputMethod = im;
    dispatcher->schedule([=] { instance->setCurrentInputMethod(inputMethod); });
}
