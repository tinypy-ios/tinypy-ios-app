import Foundation
import SwiftUI
import SwiftUtil
import UIKit
import UIPanel

public func reportCandidateAction(
  _ noticeGeneration: UInt64, _ result: String, _ reason: String, _ deleteWord: String
) {
  let failed = result != "applied" && result != "applied_by_text"
  let fields = failed ? "result=failed reason=\(reason)" : "result=\(result)"
  logLatency("candidate_action", fields: fields)
  guard !deleteWord.isEmpty else { return }
  DispatchQueue.main.async {
    vm.showCandidateActionNotice(failed ? .failed : .deleted(deleteWord), for: noticeGeneration)
  }
}

let candidateCommentFontSize: CGFloat = 11

// A glossed candidate stacks hanzi over gloss in the 36 pt phone strip (Apple's bar is 45 pt,
// but TinyPY's strip height and the expanded rows stay as measured). At 19.2/11 pt with no
// spacing the stack filled all 36 pt: about 5 pt from the hanzi to the gloss and 1 pt from the
// gloss to the key row (iPhone 17e, e2e 27). 18/10.5 pt with 1.25 pt between the lines and
// 0.75 pt below leaves about 6 pt and 1.7 pt.
private let glossedCandidateFontSize: CGFloat = 18
private let candidateGlossFontSize: CGFloat = 10.5
private let candidateGlossSpacing: CGFloat = 1.25
private let candidateGlossBottomInset: CGFloat = 0.75
/// Height the spacing above is designed for; shorter cells (a preedit row) scale it down.
private let candidateGlossDesignHeight: CGFloat = 36
/// A gloss too wide for its cell shrinks to about 9 pt, then truncates, instead of following
/// the first candidate's 50% hanzi scale down to an unreadable 5 pt.
private let candidateGlossMinimumScale: CGFloat = 0.86

private let candidatePartOfSpeechPattern = try? NSRegularExpression(
  pattern: #"\b(n|v|vt|vi|adj|adv|prep|conj|pron|num|art|int|aux|abbr|phr|idiom|part|cl|det)\."#)
private let candidateGlossParentheses = #"[ \t\r\n\f\x0B]*\([^)]*\)"#
private let candidateGlossWhitespace = #"[ \t\r\n\f\x0B]+"#

private func compactMobileGloss(_ raw: String) -> String {
  let gloss = raw.trimmingCharacters(in: .whitespacesAndNewlines)
  let hasCJK = gloss.unicodeScalars.contains { (0x4E00...0x9FFF).contains($0.value) }
  let partOfSpeech = candidatePartOfSpeechPattern?.firstMatch(
    in: gloss, range: NSRange(gloss.startIndex..., in: gloss))
  if hasCJK && gloss.contains("(") && !gloss.contains(" / ") && partOfSpeech == nil {
    return gloss
  }
  let parts = gloss.components(separatedBy: " / ").map {
    $0.replacingOccurrences(of: candidateGlossParentheses, with: "", options: .regularExpression)
      .replacingOccurrences(of: candidateGlossWhitespace, with: " ", options: .regularExpression)
      .trimmingCharacters(in: .whitespacesAndNewlines)
  }.filter { !$0.isEmpty && $0.range(of: #"^[a-z]+\.$"#, options: .regularExpression) == nil }
  guard let first = parts.first else { return gloss }
  if parts.count >= 2 {
    let dual = first + " / " + parts[1]
    if dual.utf16.count <= (hasCJK ? 9 : 14) { return dual }
  }
  return first
}

struct CandidateAction: Codable, Identifiable {
  let id: Int32
  let text: String
  let checked: Bool
  let checkable: Bool
  let separator: Bool
}

private func measuredGloss(_ text: String, size: CGFloat) -> CGFloat {
  let value = NSMutableAttributedString(
    string: text, attributes: [.font: UIFont.systemFont(ofSize: size)])
  let range = NSRange(text.startIndex..., in: text)
  for match in candidatePartOfSpeechPattern?.matches(in: text, range: range) ?? [] {
    value.addAttribute(.font, value: UIFont.italicSystemFont(ofSize: 10.5), range: match.range)
  }
  return ceil(value.size().width)
}

func compactCandidateWidths(_ candidate: CandidateEntry) -> (ideal: CGFloat, minimum: CGFloat) {
  let comment = compactMobileGloss(candidate.comment)
  let main = ceil(getTextWidth(candidate.text, comment.isEmpty ? candidateFontSize : 18))
  let gloss = measuredGloss(comment, size: candidateGlossFontSize)
  let padding = 2 * candidateHorizontalPadding
  let minimum = max(main, ceil(gloss * candidateGlossMinimumScale)) + padding
  return (max(main, gloss) + padding, minimum)
}

private let expandedTextSize: CGFloat = 20

func expandedCandidateWidth(_ candidate: CandidateEntry) -> CGFloat {
  let text = getTextWidth(candidate.text, expandedTextSize)
  let gloss =
    candidate.comment.isEmpty ? 0 : getTextWidth(candidate.comment, candidateCommentFontSize)
  return ceil(max(text, gloss))
}

private func expandedGloss(_ raw: String, width: CGFloat) -> String {
  if raw.contains(" / "), measuredGloss(raw, size: candidateCommentFontSize) <= width {
    return raw
  }
  return truncateExpandedGloss(raw, width: width) {
    measuredGloss($0, size: candidateCommentFontSize)
  }
}

func getHighlightBackground(_ colorScheme: ColorScheme) -> Color {
  return colorScheme == .dark ? darkHighlightBackground : lightHighlightBackground
}

struct CandidateView: View {
  @Environment(\.colorScheme) var colorScheme
  let candidate: CandidateEntry
  let inputContext: String
  let revision: UInt64
  let index: Int
  let highlighted: Int
  let height: CGFloat
  let expanded: Bool
  let cellWidth: CGFloat
  @State private var isPressed = false

  private var displayComment: String {
    expanded
      ? expandedGloss(candidate.comment, width: expandedCandidateGlossBudget(cellWidth))
      : compactMobileGloss(candidate.comment)
  }

  private func attributedGloss(_ comment: String) -> AttributedString {
    guard let pattern = candidatePartOfSpeechPattern else { return AttributedString(comment) }

    let matches = pattern.matches(in: comment, range: NSRange(comment.startIndex..., in: comment))
    var gloss = AttributedString()
    var start = comment.startIndex
    for match in matches {
      guard let range = Range(match.range, in: comment) else { continue }
      gloss += AttributedString(String(comment[start..<range.lowerBound]))
      var tag = AttributedString(String(comment[range]))
      tag.font = Font.system(size: 10.5).italic()
      tag.foregroundColor = candidatePartOfSpeechColor(colorScheme)
      gloss += tag
      start = range.upperBound
    }
    gloss += AttributedString(String(comment[start...]))
    return gloss
  }

  @ViewBuilder
  private var label: some View {
    let comment = displayComment
    if expanded {
      let budget = expandedCandidateGlossBudget(cellWidth)
      let overflow = getTextWidth(candidate.text, expandedTextSize) > budget
      // If the one-line preview would drop a sense, let a swipe reveal the complete entry.
      let scrolls = overflow || comment != candidate.comment
      let lines = VStack(alignment: .leading, spacing: 2) {
        Text(verbatim: candidate.text).font(.system(size: expandedTextSize))
        if !candidate.comment.isEmpty {
          Text(attributedGloss(candidate.comment))
            .font(.system(size: candidateCommentFontSize))
            .foregroundStyle(candidateGlossColor(colorScheme))
        }
      }
      .lineLimit(1)
      .fixedSize(horizontal: true, vertical: false)
      Group {
        if scrolls {
          HStack(spacing: 4) {
            ScrollView(.horizontal, showsIndicators: false) {
              lines.frame(height: height - 4)
            }
            Image(systemName: "arrow.left.and.right")
              .font(.system(size: 10))
              .foregroundStyle(.secondary)
          }
          .frame(height: height - 4)
        } else {
          lines
        }
      }
      .padding(.bottom, 4)
      .padding(.leading, expandedCandidateLeadingPadding)
      .padding(.trailing, expandedCandidateTrailingPadding)
      .frame(width: cellWidth, height: height, alignment: .leading)
    } else if comment.isEmpty {
      Text(candidate.text).font(.system(size: candidateFontSize))
        .padding(.vertical, candidateVerticalPadding)
    } else {
      let scale = min(1, height / candidateGlossDesignHeight)
      let spacing = candidateGlossSpacing * scale
      let bottomInset = candidateGlossBottomInset * scale
      let glossSize = min(candidateGlossFontSize, max(1, height / 3))
      let glossLineHeight = UIFont.systemFont(ofSize: glossSize).lineHeight
      let mainLineHeight = UIFont.systemFont(ofSize: candidateFontSize).lineHeight
      let mainRoom = height - glossLineHeight - spacing - bottomInset
      let mainSize = min(
        glossedCandidateFontSize, max(1, candidateFontSize * mainRoom / mainLineHeight))

      VStack(spacing: spacing) {
        Text(candidate.text).font(.system(size: mainSize))
        Text(attributedGloss(comment)).font(.system(size: glossSize))
          .foregroundStyle(candidateGlossColor(colorScheme))
          .minimumScaleFactor(candidateGlossMinimumScale)
      }
      .padding(.bottom, bottomInset)
      .lineLimit(1)
      .truncationMode(.tail)
      .frame(height: height)
    }
  }

  var body: some View {
    label.padding(.horizontal, expanded ? 0 : candidateHorizontalPadding)
      .frame(width: cellWidth, height: height)
      .background(index == highlighted || isPressed ? getHighlightBackground(colorScheme) : .clear)
      .cornerRadius(keyCornerRadius)
      .contentShape(Rectangle())
      .accessibilityElement(children: .ignore)
      .accessibilityLabel(Text(verbatim: candidate.text))
      .accessibilityValue(Text(verbatim: expanded ? candidate.comment : displayComment))
      .accessibilityIdentifier("TinyPYCandidate-\(index)")
      .onTapAndContextMenu(
        onTap: {
          selectCandidate(inputContext, revision, Int32(index))
        },
        onPressingChanged: { pressing in
          isPressed = pressing
        },
        {
          let actions = deserialize(
            [CandidateAction].self,
            String(getCandidateActions(inputContext, revision, Int32(index))))
          return actions.map { action in
            let deletesWord = action.text == "删词"
            return MenuItem(
              text: deletesWord ? "删除“\(candidate.text)”" : action.text,
              accessibilityIdentifier: deletesWord ? "TinyPYDeleteWord" : nil,
              anchorInGlobalSpace: true,
              action: {
                let noticeGeneration = vm.beginCandidateAction()
                activateCandidateAction(
                  inputContext, revision, Int32(index), action.id, candidate.text,
                  candidate.text.utf8.count, deletesWord, noticeGeneration)
              })
          }
        })
  }
}
