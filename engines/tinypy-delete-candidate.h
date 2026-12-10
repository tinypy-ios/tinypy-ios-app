#pragma once

namespace fcitx {

class CandidateWord;

inline constexpr int tinyPyDeleteActionId = 1;

// fcitx's generic triggerAction returns void. TinyPY deletion reports whether
// the selected candidate was written to the blacklist.
class TinyPYDeleteCandidateList {
  public:
    virtual bool deleteTinyPYWord(const CandidateWord &candidate) = 0;

  protected:
    ~TinyPYDeleteCandidateList() = default;
};

} // namespace fcitx
