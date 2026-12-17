#include "iosfrontend.h"
#include "../common/rime-mode.h"
#include "../deps/url-filter/src/url-filter.hpp"
#include "iosfrontend-swift.h"

#include <atomic>
#include <fcitx/inputpanel.h>
#include <fcitx/userinterface.h>
#include <utility>

namespace fcitx {
namespace {
std::atomic_size_t liveInputContextCount = 0;
}

IosFrontend::IosFrontend(Instance *instance)
    : instance_(instance), focusGroup_("ios", instance->inputContextManager()) {
    reloadConfig();
}

void IosFrontend::reloadConfig() {
    readAsIni(config_, ConfPath);
    SwiftFrontend::setClipboardHistoryLimit(*config_.clipboard->historyLimit);
}

void IosFrontend::save() {
    safeSaveAsIni(config_, ConfPath);
    SwiftFrontend::setClipboardHistoryLimit(*config_.clipboard->historyLimit);
}

void IosFrontend::setConfig(const RawConfig &config) {
    config_.load(config, true);
    save();
}

const Configuration *IosFrontend::getSubConfig(const std::string &path) const {
    return path == "Clipboard" ? &*config_.clipboard : nullptr;
}

void IosFrontend::setSubConfig(const std::string &path,
                               const RawConfig &config) {
    if (path == "Clipboard") {
        config_.clipboard.mutableValue()->load(config, true);
        save();
    }
}

std::string IosFrontend::filterClipboardEntry(std::string text) const {
    // Long strings are unlikely to be URLs and can take seconds to process.
    if (text.size() <= 2048 && *config_.clipboard->removeTrackingParameters) {
        return url_filter::filterTrackingParameters(std::move(text));
    }
    return text;
}

IosInputContext *
IosFrontend::findInputContext(const std::string &program,
                              const std::string &documentIdentifier) const {
    auto iter = inputContexts_.find(program);
    if (iter == inputContexts_.end() ||
        iter->second->documentIdentifier() != documentIdentifier) {
        return nullptr;
    }
    return iter->second;
}

IosInputContext &
IosFrontend::prepareInputContext(const std::string &program,
                                 const std::string &documentIdentifier,
                                 bool reset) {
    auto iter = inputContexts_.find(program);
    auto *ic = iter == inputContexts_.end() ? nullptr : iter->second;
    const bool created = !ic || ic->documentIdentifier() != documentIdentifier;
    if (created) {
        auto *oldIC = ic;
        if (oldIC && oldIC->hasFocus()) {
            oldIC->focusOut();
            focusGroup_.setFocusedInputContext(nullptr);
        }

        ic = new IosInputContext(this, instance_->inputContextManager(),
                                 program, documentIdentifier);
        ic->setFocusGroup(&focusGroup_);
        inputContexts_[program] = ic;
        if (oldIC) {
            // Keep the old context alive until the new one is registered so
            // fcitx can propagate per-program input state to the new context.
            destroyInputContext(oldIC);
        }
    }
    const bool focused = !ic->hasFocus();
    ic->focusIn();
    if (reset) {
        ic->reset();
    }
    if (created || focused || rimeAsciiModeChoice) {
        const auto applied = applyRimeAsciiMode(instance_, ic);
        if (created || focused) {
            const std::string mode =
                applied ? (*applied ? "latin" : "chinese") : "n/a";
            SwiftFrontend::logInputContextFocus(
                inputContextToken(*ic), documentIdentifier, mode, created,
                static_cast<int>(liveInputContextCount.load()));
        }
    }
    return *ic;
}

void IosFrontend::destroyInputContext(IosInputContext *ic) {
    if (ic->hasFocus()) {
        ic->focusOut();
        focusGroup_.setFocusedInputContext(nullptr);
    }
    auto iter = inputContexts_.find(ic->program());
    if (iter != inputContexts_.end() && iter->second == ic) {
        inputContexts_.erase(iter);
    }
    delete ic;
}

void IosFrontend::destroyInputContext(const std::string &program) {
    auto iter = inputContexts_.find(program);
    if (iter != inputContexts_.end()) {
        destroyInputContext(iter->second);
    }
}

bool IosFrontend::keyEvent(const std::string &program,
                           const std::string &documentIdentifier,
                           const Key &key, bool isRelease,
                           const std::string &text, unsigned int cursor,
                           unsigned int anchor, bool reset) {
    auto &ic = prepareInputContext(program, documentIdentifier, reset);
    ic.setSurroundingText(text, cursor, anchor);
    KeyEvent event(&ic, key, isRelease);
    ic.keyEvent(event);
    return event.accepted();
}

void IosFrontend::forwardKey(const std::string &program,
                             const std::string &documentIdentifier,
                             const std::string &key, const std::string &code) {
    SwiftFrontend::forwardKeyAsync(program, documentIdentifier, key, code);
}

void IosFrontend::finishQueuedReplay(const std::string &program,
                                     uint64_t replayID) {
    SwiftFrontend::finishQueuedReplayAsync(program, replayID);
}

void IosFrontend::focusIn(const std::string &program,
                          const std::string &documentIdentifier) {
    auto &ic = prepareInputContext(program, documentIdentifier, false);
    ic.updateUserInterface(UserInterfaceComponent::StatusArea);
}

void IosFrontend::focusOut(const std::string &program,
                           const std::string &documentIdentifier) {
    if (auto *ic = findInputContext(program, documentIdentifier);
        ic && ic->hasFocus()) {
        clearPredictions(program, documentIdentifier);
        ic->focusOut();
    }
}

void IosFrontend::clearPredictions(const std::string &program,
                                   const std::string &documentIdentifier) {
    // Next-word suggestions are the only candidates shown without a preedit.
    if (auto *ic = findInputContext(program, documentIdentifier)) {
        const auto &panel = ic->inputPanel();
        if (panel.preedit().empty() && panel.clientPreedit().empty() &&
            panel.candidateList()) {
            ic->reset();
        }
    }
}

void IosFrontend::resetInput(const std::string &program,
                             const std::string &documentIdentifier) {
    if (auto *ic = findInputContext(program, documentIdentifier)) {
        ic->reset();
        if (ic->hasFocus() && rimeAsciiModeChoice) {
            applyRimeAsciiMode(instance_, ic);
        }
    }
}

InputContext *IosFrontend::inputContext(const std::string &program,
                                        const std::string &documentIdentifier) {
    return findInputContext(program, documentIdentifier);
}

IosInputContext::IosInputContext(IosFrontend *frontend,
                                 InputContextManager &inputContextManager,
                                 const std::string &program,
                                 const std::string &documentIdentifier)
    : InputContext(inputContextManager, program), frontend_(frontend),
      documentIdentifier_(documentIdentifier) {
    CapabilityFlags flags = CapabilityFlag::Preedit;
    flags |= CapabilityFlag::SurroundingText;
    setCapabilityFlags(flags);
    created();
    ++liveInputContextCount;
}

IosInputContext::~IosInputContext() {
    destroy();
    auto count = --liveInputContextCount;
    FCITX_INFO() << "Destroy IC program=" << program()
                 << " document=" << documentIdentifier_
                 << " liveInputContexts=" << count;
}

void IosInputContext::deleteSurroundingTextImpl(int offset, unsigned int size) {
    SwiftFrontend::deleteSurroundingTextAsync(program(), documentIdentifier_,
                                              offset, size);
}

void IosInputContext::commitStringImpl(const std::string &text) {
    SwiftFrontend::commitStringAsync(program(), documentIdentifier_, text);
}

void IosInputContext::updatePreeditImpl() {
    auto preedit =
        frontend_->instance()->outputFilter(this, inputPanel().clientPreedit());
    SwiftFrontend::setPreeditAsync(program(), documentIdentifier_,
                                   preedit.toString(), preedit.cursor());
}

void IosInputContext::setSurroundingText(const std::string &text,
                                         unsigned int cursor,
                                         unsigned int anchor) {
    surroundingText().setText(text, cursor, anchor);
    updateSurroundingText();
}
} // namespace fcitx

FCITX_ADDON_FACTORY_V2(iosfrontend, fcitx::IosFrontendFactory);
