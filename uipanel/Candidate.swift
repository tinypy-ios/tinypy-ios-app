import Foundation
import SwiftUI
import SwiftUtil
import UIKit
import UIPanel

let candidateCommentFontSize: CGFloat = 11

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
  let minimumWidth: CGFloat?
  @State private var isPressed = false

  private var displayComment: String {
    expanded ? candidate.comment : compactMobileGloss(candidate.comment)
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
    if comment.isEmpty {
      Text(candidate.text).font(.system(size: candidateFontSize))
        .padding(.vertical, candidateVerticalPadding)
    } else {
      let glossSize = min(candidateCommentFontSize, max(1, height / 3))
      let glossLineHeight = UIFont.systemFont(ofSize: glossSize).lineHeight
      let mainLineHeight = UIFont.systemFont(ofSize: candidateFontSize).lineHeight
      let mainSize = min(
        candidateFontSize, max(1, candidateFontSize * (height - glossLineHeight) / mainLineHeight))

      VStack(spacing: 0) {
        Text(candidate.text).font(.system(size: mainSize))
        Text(attributedGloss(comment)).font(.system(size: glossSize))
          .foregroundStyle(candidateGlossColor(colorScheme))
      }
      .lineLimit(expanded ? nil : 1)
      .truncationMode(.tail)
      .frame(height: height)
    }
  }

  var body: some View {
    label.padding(.horizontal, candidateHorizontalPadding)
      .background(index == highlighted || isPressed ? getHighlightBackground(colorScheme) : .clear)
      .cornerRadius(keyCornerRadius)
      .frame(minWidth: minimumWidth)
      .frame(height: expanded ? height : nil)
      .contentShape(Rectangle())
      .accessibilityElement(children: .ignore)
      .accessibilityLabel(Text(verbatim: candidate.text))
      .accessibilityValue(Text(verbatim: displayComment))
      .accessibilityIdentifier("TinyPYCandidate-\(index)")
      .onTapGesture {
        selectCandidate(inputContext, revision, Int32(index))
      }.onContextMenu(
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
              action: { activateCandidateAction(inputContext, revision, Int32(index), action.id) })
          }
        })
  }
}
