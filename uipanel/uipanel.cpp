#include <algorithm>
#include <fcitx/action.h>
#include <fcitx/inputcontextmanager.h>
#include <fcitx/inputmethodentry.h>
#include <fcitx/inputpanel.h>
#include <fcitx/menu.h>
#include <fcitx/statusarea.h>
#include <fcitx/userinterfacemanager.h>
#include <nlohmann/json.hpp>

#include "../common/rime-mode.h"
#include "../common/util.h"
#include "../engines/tinypy-delete-candidate.h"
#include "keyboardui-swift.h"
#include "uipanel-public.h"
#include "uipanel.h"

namespace fcitx {

namespace {

int hexValue(char value) {
    if (value >= '0' && value <= '9') {
        return value - '0';
    }
    if (value >= 'a' && value <= 'f') {
        return value - 'a' + 10;
    }
    if (value >= 'A' && value <= 'F') {
        return value - 'A' + 10;
    }
    return -1;
}

InputContext *findInputContext(Instance *instance, std::string_view token) {
    ICUUID uuid;
    if (token.size() != uuid.size() * 2) {
        return nullptr;
    }
    for (size_t i = 0; i < uuid.size(); ++i) {
        int high = hexValue(token[i * 2]);
        int low = hexValue(token[i * 2 + 1]);
        if (high < 0 || low < 0) {
            return nullptr;
        }
        uuid[i] = static_cast<uint8_t>((high << 4) | low);
    }
    return instance->inputContextManager().findByUUID(uuid);
}

constexpr char scriptActionName[] = "fcitx-rime-rime_ice-traditionalization";

// Only the dispatcher accesses this choice. A missing preference leaves
// Rime's own initial setting intact.
int &scriptChoice() {
    static int choice = KeyboardUI::savedTraditionalization();
    return choice;
}

int scriptValue(Action *action, InputContext *ic) {
    const auto text = action->shortText(ic);
    if (text == "简 → 繁") {
        return 0;
    }
    if (text == "繁 → 简") {
        return 1;
    }
    return -1;
}

void toggleScript(InputContext *ic, Action *action) {
    const int before = scriptValue(action, ic);
    if (before < 0) {
        return;
    }
    auto &choice = scriptChoice();
    const int previous = choice;
    choice = 1 - before;
    action->activate(ic);
    if (scriptValue(action, ic) == choice) {
        KeyboardUI::saveTraditionalization(choice == 1);
    } else {
        choice = previous;
    }
    ic->updateUserInterface(UserInterfaceComponent::StatusArea);
}

bool rimeAsciiMode(Instance *instance, InputContext *ic) {
    auto *action = rimeAction(instance, ic, rimeLatinModeAction);
    return action &&
           (rimeAsciiModeChoice ? *rimeAsciiModeChoice : action->isChecked(ic));
}

void toggleRimeAsciiMode(InputContext *ic, Action *action) {
    const bool before = action->isChecked(ic);
    rimeAsciiModeChoice = !rimeAsciiModeChoice.value_or(before);
    if (before != *rimeAsciiModeChoice) {
        action->activate(ic);
    } else {
        ic->updateUserInterface(UserInterfaceComponent::StatusArea);
    }
    KeyboardUI::logLatinModeToggle(inputContextToken(*ic), before,
                                   action->isChecked(ic));
}

} // namespace

static constexpr int initialBulkCandidateCount = 72;

static std::string displayCandidateText(Instance *instance, InputContext *ic,
                                        const CandidateWord &word) {
    return instance->outputFilter(ic, word.text()).toString();
}

static KeyboardUI::CandidateEntry convertCandidate(Instance *instance,
                                                   InputContext *inputContext,
                                                   const CandidateWord &word) {
    return KeyboardUI::CandidateEntry::init(
        displayCandidateText(instance, inputContext, word),
        word.comment().toString());
}

UIPanel *ui;

UIPanel::UIPanel(Instance *instance) : instance_(instance) {
    ui = this;
    eventHandler_ = instance_->watchEvent(
        EventType::InputContextInputMethodActivated, EventWatcherPhase::Default,
        [this](Event &event) {
            auto &icEvent = static_cast<InputContextEvent &>(event);
            auto *ic = icEvent.inputContext();
            if (!ic) {
                return;
            }
            auto im = instance_->currentInputMethod();
            KeyboardUI::setCurrentInputMethodAsync(ic->program(),
                                                   inputContextToken(*ic), im);
        });
}

void UIPanel::update(UserInterfaceComponent component,
                     InputContext *inputContext) {
    switch (component) {
    case UserInterfaceComponent::InputPanel: {
        if (!inputContext->hasFocus()) {
            break;
        }
        const InputPanel &inputPanel = inputContext->inputPanel();
        const auto &list = inputPanel.candidateList();
        candidateSnapshot_ = list;
        ++candidateRevision_;
        std::string auxUp, preedit;
        if (!inputPanel.empty()) {
            auxUp = instance_->outputFilter(inputContext, inputPanel.auxUp())
                        .toString();
            preedit =
                instance_->outputFilter(inputContext, inputPanel.preedit())
                    .toString();
        } else if (!inputPanel.overlayMessage().empty()) {
            auxUp = inputPanel.overlayMessage().toString();
        }
        auto caret = inputPanel.preedit().cursor();
        bool hasClientPreedit = !inputPanel.clientPreedit().empty();
        int size = 0;
        auto candidates = swift::Array<KeyboardUI::CandidateEntry>::init();
        int highlighted = -1;
        if (list) {
            const auto &bulk = list->toBulk();
            if (bulk) {
                return expand(*inputContext, auxUp, preedit, caret,
                              hasClientPreedit, list);
            }
            size = list->size();
            for (int i = 0; i < size; i++) {
                const auto &candidate = list->candidate(i);
                candidates.append(
                    convertCandidate(instance_, inputContext, candidate));
            }
            highlighted = list->cursorIndex();
        }
        bool hasPrev = false, hasNext = false;
        if (list) {
            if (auto *pageable = list->toPageable()) {
                hasPrev = pageable->hasPrev();
                hasNext = pageable->hasNext();
            }
        }
        KeyboardUI::setCandidatesAsync(
            inputContext->program(), inputContextToken(*inputContext), auxUp,
            preedit, caret, candidates, candidateRevision_, highlighted, false,
            hasClientPreedit, "[]", hasPrev, hasNext, false,
            rimeAsciiMode(instance_, inputContext));
        break;
    }
    case UserInterfaceComponent::StatusArea:
        updateStatusArea(*inputContext);
        break;
    }
}

static swift::Array<KeyboardUI::CandidateEntry>
getBulkCandidates(Instance *instance, InputContext &ic, CandidateList &list,
                  int start, int count, bool &endReached) {
    auto candidates = swift::Array<KeyboardUI::CandidateEntry>::init();
    const auto &bulk = list.toBulk();
    if (!bulk) {
        return candidates;
    }
    int size = bulk->totalSize();
    int end = size < 0 ? start + count : std::min(start + count, size);
    endReached = size == end;

    for (int i = start; i < end; ++i) {
        try {
            auto &candidate = bulk->candidateFromAll(i);
            candidates.append(convertCandidate(instance, &ic, candidate));
        } catch (const std::invalid_argument &e) {
            // size == -1 but actual limit is reached
            endReached = true;
            break;
        }
    }
    return candidates;
}

static void pushAction(nlohmann::json &j, const CandidateAction &action) {
    j.push_back({{"id", action.id()},
                 {"text", action.text()},
                 {"checked", action.isChecked()},
                 {"checkable", action.isCheckable()},
                 {"separator", action.isSeparator()}});
}

static std::string serializeTabActions(TabbedCandidateList *tabbedList) {
    auto j = nlohmann::json::array();
    if (tabbedList) {
        for (const auto &action : tabbedList->tabActions()) {
            pushAction(j, action);
        }
    }
    return j.dump();
}

void UIPanel::expand(InputContext &ic, const std::string &auxUp,
                     const std::string &preedit, int caret,
                     bool hasClientPreedit,
                     std::shared_ptr<CandidateList> list) {
    bool endReached = false;
    auto candidates = getBulkCandidates(instance_, ic, *list, 0,
                                        initialBulkCandidateCount, endReached);
    auto tabActions = serializeTabActions(list->toTabbed());
    KeyboardUI::setCandidatesAsync(
        ic.program(), inputContextToken(ic), auxUp, preedit, caret, candidates,
        candidateRevision_, 0, true, hasClientPreedit, tabActions, false, false,
        endReached, rimeAsciiMode(instance_, &ic));
}

std::shared_ptr<CandidateList>
UIPanel::candidateListForRevision(InputContext *inputContext,
                                  uint64_t revision) const {
    if (!inputContext || !inputContext->hasFocus() ||
        revision != candidateRevision_) {
        return {};
    }
    const auto &current = inputContext->inputPanel().candidateList();
    auto snapshot = candidateSnapshot_.lock();
    return snapshot == current ? snapshot : nullptr;
}

void UIPanel::scroll(const std::string &inputContext, uint64_t revision,
                     int start, int count) {
    auto *ic = findInputContext(instance_, inputContext);
    auto list = candidateListForRevision(ic, revision);
    if (!list) {
        return;
    }
    bool endReached = false;
    auto candidates =
        getBulkCandidates(instance_, *ic, *list, start, count, endReached);
    KeyboardUI::scrollAsync(ic->program(), inputContext, candidates, revision,
                            endReached);
}

void UIPanel::page(const std::string &inputContext, bool next) {
    auto *ic = findInputContext(instance_, inputContext);
    if (!ic) {
        return;
    }
    const auto &list = ic->inputPanel().candidateList();
    if (!list)
        return;
    auto *pageableList = list->toPageable();
    if (!pageableList)
        return;
    next ? pageableList->next() : pageableList->prev();
    // UI is responsible for updating UI
    ic->updateUserInterface(UserInterfaceComponent::InputPanel);
}

KeyboardUI::StatusAreaAction convertAction(Action *action, InputContext *ic) {
    auto children = swift::Array<KeyboardUI::StatusAreaAction>::init();
    if (auto *menu = action->menu()) {
        for (auto *subAction : menu->actions()) {
            children.append(convertAction(subAction, ic));
        }
    }
    return KeyboardUI::StatusAreaAction::init(
        action->id(), action->shortText(ic), action->icon(ic),
        action->isChecked(ic), action->isSeparator(), children);
}

void UIPanel::updateStatusArea(InputContext &ic) {
    if (!ic.hasFocus()) {
        return;
    }
    auto actions = swift::Array<KeyboardUI::StatusAreaAction>::init();
    auto &statusArea = ic.statusArea();
    auto *script = rimeAction(instance_, &ic, scriptActionName);
    for (auto *action : statusArea.allActions()) {
        if (!action->id()) {
            // Not registered with UI manager.
            continue;
        }
        if (action == script && scriptChoice() >= 0) {
            const int current = scriptValue(action, &ic);
            if (current >= 0 && current != scriptChoice()) {
                action->activate(&ic);
            }
        }
        actions.append(convertAction(action, &ic));
    }
    KeyboardUI::setStatusAreaAsync(ic.program(), inputContextToken(ic), actions,
                                   rimeAsciiMode(instance_, &ic));
}

} // namespace fcitx

FCITX_ADDON_FACTORY_V2(uipanel, fcitx::UIPanelFactory);

bool inputContextIsFocused(const char *inputContext) {
    std::string token = inputContext;
    return with_fcitx([&] {
        auto *ic = fcitx::findInputContext(instance.get(), token);
        return ic && ic->hasFocus();
    });
}

void scroll(const char *inputContext, uint64_t revision, int start, int count) {
    std::string token = inputContext;
    dispatcher->schedule(
        [=] { fcitx::ui->scroll(token, revision, start, count); });
}

void page(const char *inputContext, bool next) {
    std::string token = inputContext;
    dispatcher->schedule([=] { fcitx::ui->page(token, next); });
}

std::string getCandidateActions(const char *inputContext, uint64_t revision,
                                int index) {
    std::string token = inputContext;
    return with_fcitx([&]() -> std::string {
        auto j = nlohmann::json::array();
        auto *ic = fcitx::findInputContext(instance.get(), token);
        do {
            auto list = fcitx::ui->candidateListForRevision(ic, revision);
            if (!list) {
                break;
            }
            auto *actionableList = list->toActionable();
            if (!actionableList) {
                break;
            }
            const auto &bulk = list->toBulk();
            try {
                auto &candidate = bulk ? bulk->candidateFromAll(index)
                                       : list->candidate(index);
                if (actionableList->hasAction(candidate)) {
                    for (const auto &action :
                         actionableList->candidateActions(candidate)) {
                        pushAction(j, action);
                    }
                }
            } catch (const std::invalid_argument &e) {
                FCITX_ERROR() << "action candidate index out of range";
            }
        } while (0);
        return j.dump();
    });
}

struct CandidateActionOutcome {
    const char *result;
    const char *reason = "";
};

static bool offersCandidateAction(const fcitx::ActionableCandidateList &list,
                                  const fcitx::CandidateWord &word, int id) {
    if (!list.hasAction(word)) {
        return false;
    }
    const auto actions = list.candidateActions(word);
    return std::any_of(actions.begin(), actions.end(),
                       [id](const auto &action) { return action.id() == id; });
}

static bool runCandidateAction(fcitx::ActionableCandidateList &list,
                               const fcitx::CandidateWord &candidate, int id,
                               bool deletesWord) {
    if (deletesWord) {
        auto *deletion =
            dynamic_cast<fcitx::TinyPYDeleteCandidateList *>(&list);
        return deletion && id == fcitx::tinyPyDeleteActionId &&
               deletion->deleteTinyPYWord(candidate);
    }
    list.triggerAction(candidate, id);
    return true;
}

static CandidateActionOutcome
performCandidateAction(const std::string &token, uint64_t revision, int index,
                       int id, const std::string &text, bool deletesWord) {
    auto *ic = fcitx::findInputContext(instance.get(), token);
    if (!ic || !ic->hasFocus()) {
        return {"failed", "no_focus"};
    }
    auto list = fcitx::ui->candidateListForRevision(ic, revision);
    const bool matchByText = !list;
    if (matchByText) {
        list = ic->inputPanel().candidateList();
    }
    if (!list) {
        return {"failed", "stale_list_no_match"};
    }
    auto *actionableList = list->toActionable();
    if (!actionableList) {
        return {"failed", "not_actionable"};
    }
    const auto *bulk = list->toBulk();
    if (!matchByText) {
        const auto &candidate =
            bulk ? bulk->candidateFromAll(index) : list->candidate(index);
        if (fcitx::displayCandidateText(instance.get(), ic, candidate) !=
            text) {
            return {"failed", "stale_list_no_match"};
        }
        if (!offersCandidateAction(*actionableList, candidate, id)) {
            return {"failed", "no_action"};
        }
        if (!runCandidateAction(*actionableList, candidate, id, deletesWord)) {
            return {"failed", "delete_not_applied"};
        }
        return {"applied"};
    }

    const int size = bulk ? bulk->totalSize() : list->size();
    const int end = size < 0 ? fcitx::initialBulkCandidateCount
                             : std::min(size, fcitx::initialBulkCandidateCount);
    bool foundText = false;
    for (int i = 0; i < end; ++i) {
        const fcitx::CandidateWord *candidate;
        try {
            candidate = bulk ? &bulk->candidateFromAll(i) : &list->candidate(i);
        } catch (const std::invalid_argument &) {
            if (bulk && size < 0) {
                // Bulk lists with an unknown size signal their end this way.
                break;
            }
            throw;
        }
        if (fcitx::displayCandidateText(instance.get(), ic, *candidate) !=
            text) {
            continue;
        }
        foundText = true;
        if (offersCandidateAction(*actionableList, *candidate, id)) {
            if (!runCandidateAction(*actionableList, *candidate, id,
                                    deletesWord)) {
                return {"failed", "delete_not_applied"};
            }
            return {"applied_by_text"};
        }
    }
    return {"failed", foundText ? "no_action" : "stale_list_no_match"};
}

void activateCandidateAction(const char *inputContext, uint64_t revision,
                             int index, int id, const char *candidateText,
                             std::size_t candidateTextSize, bool deletesWord,
                             uint64_t noticeGeneration) {
    dispatcher->schedule([token = std::string(inputContext),
                          text = std::string(candidateText, candidateTextSize),
                          revision, index, id, deletesWord, noticeGeneration] {
        CandidateActionOutcome outcome;
        try {
            outcome = performCandidateAction(token, revision, index, id, text,
                                             deletesWord);
        } catch (...) {
            outcome = {"failed", "exception"};
        }
        KeyboardUI::reportCandidateAction(
            noticeGeneration, std::string(outcome.result),
            std::string(outcome.reason), deletesWord ? text : std::string());
    });
}

void activateCandidateTabAction(const char *inputContext, int id) {
    std::string token = inputContext;
    dispatcher->schedule([=] {
        auto *ic = fcitx::findInputContext(instance.get(), token);
        if (!ic) {
            return;
        }
        const auto &list = ic->inputPanel().candidateList();
        if (!list) {
            return;
        }
        auto *tabbedList = list->toTabbed();
        if (!tabbedList) {
            return;
        }
        tabbedList->triggerTabAction(id);
    });
}

void selectCandidate(const char *inputContext, uint64_t revision, int index) {
    std::string token = inputContext;
    dispatcher->schedule([=] {
        auto *ic = fcitx::findInputContext(instance.get(), token);
        auto list = fcitx::ui->candidateListForRevision(ic, revision);
        if (!list)
            return;
        const auto &bulk = list->toBulk();
        try {
            const auto &candidate =
                bulk ? bulk->candidateFromAll(index) : list->candidate(index);
            // Engine is responsible for updating UI
            candidate.select(ic);
        } catch (const std::invalid_argument &e) {
            FCITX_ERROR() << "select candidate index out of range";
        }
    });
}

void toggleRimeAsciiMode(const char *inputContext) {
    std::string token = inputContext;
    dispatcher->schedule([=] {
        auto *ic = fcitx::findInputContext(instance.get(), token);
        if (ic && ic->hasFocus()) {
            if (auto *action = fcitx::rimeAction(instance.get(), ic,
                                                 fcitx::rimeLatinModeAction)) {
                fcitx::toggleRimeAsciiMode(ic, action);
            }
        }
    });
}

void commitCandidatesThenInsert(const char *inputContext, const char *text) {
    std::string token = inputContext, literal = text;
    dispatcher->schedule([=] {
        auto *ic = fcitx::findInputContext(instance.get(), token);
        if (ic && ic->hasFocus()) {
            if (auto *action = fcitx::rimeAction(instance.get(), ic,
                                                 "fcitx-rime-commit-first")) {
                action->activate(ic);
            }
            ic->commitString(literal);
            const auto &panel = ic->inputPanel();
            if (!literal.empty() && panel.preedit().empty() &&
                panel.clientPreedit().empty() && panel.candidateList()) {
                ic->reset();
            }
        }
    });
}

void activateStatusAreaAction(const char *inputContext, int id) {
    std::string token = inputContext;
    dispatcher->schedule([=] {
        if (auto *ic = fcitx::findInputContext(instance.get(), token);
            ic && ic->hasFocus()) {
            auto *action =
                instance->userInterfaceManager().lookupActionById(id);
            if (action &&
                action == fcitx::rimeAction(instance.get(), ic,
                                            fcitx::rimeLatinModeAction)) {
                fcitx::toggleRimeAsciiMode(ic, action);
            } else if (action &&
                       action == fcitx::rimeAction(instance.get(), ic,
                                                   fcitx::scriptActionName)) {
                fcitx::toggleScript(ic, action);
            } else if (action) {
                action->activate(ic);
            }
        }
    });
}
