#pragma once

#include <cstdint>
#include <string>

void startFcitx(const char *appBundlePath, const char *xdgDataDirs,
                const char *appGroupPath);
void startKeyboardFcitx(const char *appBundlePath, const char *xdgDataDirs,
                        const char *appGroupPath);
void setLocale(const char *locale);

void focusIn(const char *program, const char *documentIdentifier);
void focusOut(const char *program, const char *documentIdentifier);
// Calls done(context) on the engine's thread once the input context is gone.
void destroyInputContext(const char *program, void (*done)(void *),
                         void *context);
void processKey(const char *program, const char *documentIdentifier,
                const char *key, const char *code, unsigned int modifiers,
                const char *surroundingText, unsigned int cursor,
                unsigned int anchor, bool reset);
void forwardQueuedKey(const char *program, const char *documentIdentifier,
                      const char *key, const char *code);
void finishQueuedReplay(const char *program, uint64_t replayID);
void resetInput(const char *program, const char *documentIdentifier);
void clearPredictions(const char *program, const char *documentIdentifier);
void triggerUnicode(const char *program, const char *documentIdentifier);
void triggerQuickPhrase(const char *program, const char *documentIdentifier);
bool isClipboardMonitoringEnabled();
void setClipboardMonitoringEnabled(bool enabled);
bool isClipboardReturnAfterPasteEnabled();
bool isClipboardMaskSensitiveEnabled();
bool isClipboardSuggestionEnabled();
int getClipboardSuggestionTimeout();
std::string filterClipboardEntry(const char *text);
// The same as a C string, valid until the next call on this thread.
const char *filterClipboardEntryCString(const char *text);
void reload();
void toggle();

void setCurrentInputMethod(const char *inputMethod);
void setInputMethods(const char *json);
std::string getAllInputMethods();
std::string getInputMethods();

std::string getConfig(const char *uri);
void setConfig(const char *uri, const char *value);
std::string getAddons();
bool isRegexValid(const char *regex);
