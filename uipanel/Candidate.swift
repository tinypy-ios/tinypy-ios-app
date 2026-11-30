import SwiftUI
import SwiftUtil
import UIKit
import UIPanel

let candidateCommentFontSize: CGFloat = 11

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
  @State private var isPressed = false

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
        Text(candidate.comment).font(.system(size: glossSize))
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
            MenuItem(
              text: action.text,
              action: { activateCandidateAction(inputContext, revision, Int32(index), action.id) })
          }
        })
  }
}
