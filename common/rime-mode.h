#pragma once

#include <fcitx/action.h>
#include <fcitx/inputcontext.h>
#include <fcitx/inputmethodentry.h>
#include <fcitx/instance.h>
#include <fcitx/userinterfacemanager.h>
#include <optional>
#include <string>

namespace fcitx {

inline std::optional<bool> rimeAsciiModeChoice;
inline constexpr char rimeLatinModeAction[] = "fcitx-rime-latin-mode";

inline std::string inputContextToken(const InputContext &inputContext) {
    constexpr char hexDigits[] = "0123456789abcdef";
    std::string result;
    result.reserve(inputContext.uuid().size() * 2);
    for (auto byte : inputContext.uuid()) {
        result.push_back(hexDigits[byte >> 4]);
        result.push_back(hexDigits[byte & 0xf]);
    }
    return result;
}

inline Action *rimeAction(Instance *instance, InputContext *ic,
                          const char *name) {
    const auto *entry = instance->inputMethodEntry(ic);
    return entry && entry->uniqueName() == "rime"
               ? instance->userInterfaceManager().lookupAction(name)
               : nullptr;
}

inline std::optional<bool> applyRimeAsciiMode(Instance *instance,
                                              InputContext *ic) {
    auto *action = rimeAction(instance, ic, rimeLatinModeAction);
    if (!action) {
        return std::nullopt;
    }
    const bool before = action->isChecked(ic);
    if (rimeAsciiModeChoice && before != *rimeAsciiModeChoice) {
        action->activate(ic);
        return action->isChecked(ic);
    }
    return before;
}

} // namespace fcitx
