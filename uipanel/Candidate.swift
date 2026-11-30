import Foundation
import SwiftUI
import SwiftUtil
import UIKit
import UIPanel

let candidateCommentFontSize: CGFloat = 11

private let candidatePartOfSpeechPattern = try? NSRegularExpression(
  pattern: #"\b(n|v|vt|vi|adj|adv|prep|conj|pron|num|art|int|aux|abbr)\."#)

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

  private var attributedGloss: AttributedString {
    let comment = candidate.comment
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
    if candidate.comment.isEmpty {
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
        Text(attributedGloss).font(.system(size: glossSize))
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
      .accessibilityValue(Text(verbatim: candidate.comment))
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
