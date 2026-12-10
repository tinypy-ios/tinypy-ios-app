#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

bool inputContextIsFocused(const char *inputContext);
std::string getCandidateActions(const char *inputContext, uint64_t revision,
                                int index);
void activateCandidateAction(const char *inputContext, uint64_t revision,
                             int index, int id, const char *candidateText,
                             std::size_t candidateTextSize, bool deletesWord,
                             uint64_t noticeGeneration);
void activateCandidateTabAction(const char *inputContext, int id);
void selectCandidate(const char *inputContext, uint64_t revision, int index);
void toggleRimeAsciiMode(const char *inputContext);
void commitCandidatesThenInsert(const char *inputContext, const char *text);
void activateStatusAreaAction(const char *inputContext, int id);
void scroll(const char *inputContext, uint64_t revision, int start, int count);
void page(const char *inputContext, bool next);
