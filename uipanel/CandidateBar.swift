import SwiftUI
import UIPanel

let auxPreeditRatio = 0.32  // Same with fcitx5-keyboard-web
let candidateCountInRow = 10
let candidateCountInScreen = 36
let expandIconRatio = 0.3
let expandButtonRatio = 0.8
let expandDividerRatio = 0.6
private let expandDividerColor = Color(
  .sRGB, red: 179 / 255.0, green: 180 / 255.0, blue: 186 / 255.0, opacity: 1)
private let modernExpandButtonWidth: CGFloat = 45
private let modernExpandIconWidth: CGFloat = 16
private let modernExpandDividerHeight: CGFloat = 34
private let candidateTrailingFadeWidth: CGFloat = 16

private struct CandidateTrailingFade: ViewModifier {
  @State private var hasTrailingOverflow = true

  @ViewBuilder
  func body(content: Content) -> some View {
    if #available(iOS 18, *) {
      content.onScrollGeometryChange(for: Bool.self) { geometry in
        geometry.contentOffset.x + geometry.containerSize.width
          < geometry.contentSize.width + geometry.contentInsets.trailing - 1
      } action: { _, overflows in
        hasTrailingOverflow = overflows
      }
      .mask(alignment: .trailing) {
        if hasTrailingOverflow {
          fadeMask
        } else {
          Rectangle()
        }
      }
    } else {
      content.mask(alignment: .trailing) { fadeMask }
    }
  }

  private var fadeMask: some View {
    HStack(spacing: 0) {
      Rectangle()
      LinearGradient(colors: [.black, .clear], startPoint: .leading, endPoint: .trailing)
        .frame(width: candidateTrailingFadeWidth)
    }
  }
}

private func preeditWithCaret(_ preedit: String, _ caret: Int) -> String {
  if preedit.isEmpty {
    return ""
  }
  var index = 0
  if caret > 0 {
    var utf8 = 0
    for char in preedit {
      index += 1
      utf8 += char.utf8.count
      if utf8 == caret {
        break
      }
    }
  }
  return String(preedit.prefix(index) + "‸" + preedit.suffix(preedit.count - index))
}

struct CandidateBarView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.displayScale) private var displayScale
  @Environment(\.totalHeight) var totalHeight

  let width: CGFloat
  let auxUp: String
  let preedit: String
  let caret: Int
  let candidates: [CandidateEntry]
  let inputContext: String
  let revision: UInt64
  let highlighted: Int
  let rowItemCount: [Int]
  let tabActions: [CandidateAction]
  let batch: Int
  let scrollEnd: Bool
  let hasPrev: Bool
  let hasNext: Bool
  let enterLabel: String
  let enterHighlight: Bool
  let hasPreedit: Bool
  let showsLayerBackButton: Bool
  @Binding var expanded: Bool
  @Binding var pendingScroll: Int
  @State private var visibleRows = Set<Int>()
  @State private var scrollMetrics = ScrollMetrics()

  // iOS 18+ reads the real scroll offset; older iOS approximates via visibleRows
  // (the first/last row has fully left the viewport).
  private var scrollDisabledState: (up: Bool, down: Bool) {
    let isBulk = pendingScroll >= 0
    if #available(iOS 18.0, *) {
      return (
        isBulk ? scrollMetrics.offset <= 1 : !hasPrev,
        isBulk
          ? scrollEnd
            && scrollMetrics.offset
              >= scrollMetrics.contentHeight - scrollMetrics.containerHeight - 1
          : !hasNext
      )
    } else {
      return (
        isBulk ? (visibleRows.min() ?? 0) == 0 : !hasPrev,
        isBulk
          ? scrollEnd && (visibleRows.max() ?? -1) >= rowItemCount.count - 1 : !hasNext
      )
    }
  }

  // Row at the top of the expanded grid. LazyVStack keeps rows that scrolled away
  // rendered without onDisappear, so visibleRows.min() stayed at 0 and a second tap on
  // the down arrow scrolled to row 5 again. iOS 18+ reads the real scroll offset.
  private func topRow(_ rowPitch: CGFloat) -> Int {
    if #available(iOS 18.0, *), rowPitch > 0 {
      return max(Int((scrollMetrics.offset / rowPitch).rounded()), 0)
    }
    return visibleRows.min() ?? 0
  }

  private func loadMoreCandidates(_ start: Int, _ count: Int) {
    if pendingScroll < start {
      pendingScroll = start
      scroll(inputContext, revision, Int32(start), Int32(count))
    }
  }

  var body: some View {
    let barHeight = getBarHeight(totalHeight)
    let keyboardHeight = getKeyboardHeight(totalHeight)
    let modern = usesModernPhoneLayout
    let dividerColor = modern ? modernCandidateDividerColor(colorScheme) : expandDividerColor
    let hasAuxPreedit = !auxUp.isEmpty || !preedit.isEmpty
    let compactPreedit = modern && !expanded
    let preeditHeight: CGFloat = compactPreedit ? 11 : barHeight * auxPreeditRatio
    let expandWidth = modern && !expanded ? modernExpandButtonWidth : barHeight * expandButtonRatio
    let iconWidth = modern && !expanded ? modernExpandIconWidth : barHeight * expandIconRatio
    let barHeightExcludePreedit = hasAuxPreedit ? barHeight - preeditHeight : barHeight
    let marginTop = max((5 * barHeightExcludePreedit - keyboardHeight) / 11, 0)
    let paddingBottom = max((keyboardHeight - 5 * barHeightExcludePreedit) / 6, 0)
    let expandedListHeight = barHeightExcludePreedit + keyboardHeight - marginTop
    let expandedCandidateHeight = expandedListHeight / 6 - paddingBottom
    let expandedRowPitch = expandedListHeight / 6  // candidate height + paddingBottom
    let expandedListWidth = width * 4 / 5
    let tabActionColumnWidth = expandedListWidth / 6
    let candidateListWidth =
      tabActions.isEmpty ? expandedListWidth : expandedListWidth - tabActionColumnWidth

    ScrollViewReader { proxy in
      HStack(spacing: 0) {
        VStack(alignment: .leading, spacing: 0) {
          if hasAuxPreedit {
            Text(auxUp + preeditWithCaret(preedit, caret))
              .font(.system(size: compactPreedit ? 9 : preeditFontSize))
              .lineLimit(compactPreedit ? 1 : nil)
              .frame(height: preeditHeight)
              .padding([.leading], 4)
          }

          if expanded {
            if marginTop > 0 {
              Spacer().frame(height: marginTop)
            }
            HStack(spacing: 0) {
              if !tabActions.isEmpty {
                CandidateTabActionColumnView(
                  inputContext: inputContext, actions: tabActions, width: tabActionColumnWidth,
                  actionHeight: expandedCandidateHeight,
                  paddingBottom: paddingBottom,
                  height: expandedListHeight)
              }
              ScrollView(.vertical) {
                LazyVStack(spacing: 0) {
                  ForEach(rowItemCount.indices, id: \.self) { row in
                    HStack(spacing: 0) {
                      ForEach(0..<rowItemCount[row], id: \.self) { col in
                        let index = rowItemCount.prefix(row).reduce(0, +) + col
                        if index < candidates.count {
                          CandidateView(
                            candidate: candidates[index], inputContext: inputContext,
                            revision: revision, index: index, highlighted: highlighted,
                            height: expandedCandidateHeight, expanded: true,
                            minimumWidth: width / 8
                          )
                          .id(revision)
                        }
                      }
                    }.onAppear {
                      visibleRows.insert(row)
                      if pendingScroll >= 0 && !scrollEnd && row == rowItemCount.count - 5 {
                        loadMoreCandidates(candidates.count, candidateCountInScreen)
                      }
                    }.onDisappear {
                      visibleRows.remove(row)
                    }
                    if paddingBottom > 0 {
                      Spacer().frame(height: paddingBottom)
                    }
                  }
                }
              }.frame(width: candidateListWidth, height: expandedListHeight)
                .scrollIndicators(.hidden)  // Hide scroll bar as native keyboard.
                .onChange(of: batch) { _ in
                  proxy.scrollTo(0, anchor: .leading)
                }
                .onScrollMetricsChange { scrollMetrics = $0 }
            }
          } else {
            ScrollView(.horizontal) {
              // LazyHStack triggers onAppear only when a candidate scrolls into view.
              LazyHStack(spacing: candidateGap) {
                ForEach(Array(candidates.enumerated()), id: \.offset) { index, candidate in
                  CandidateView(
                    candidate: candidate, inputContext: inputContext,
                    revision: revision, index: index, highlighted: highlighted,
                    height: barHeightExcludePreedit, expanded: false, minimumWidth: nil
                  ).onAppear {
                    if pendingScroll >= 0 && !scrollEnd
                      && index == candidates.count - candidateCountInRow
                    {
                      loadMoreCandidates(candidates.count, candidateCountInRow)
                    }
                  }
                }
                Spacer()
              }.frame(
                height: barHeightExcludePreedit
              )
              // Re-render so the first candidate exists when scrolling back to it.
              .id(batch)
            }.scrollIndicators(.hidden)  // Hide scroll bar as native keyboard.
              .modifier(CandidateTrailingFade())
              .padding(.leading, modern ? modernPhoneKeySideInset + 3 : columnGap / 2)
              .onChange(of: [batch, highlighted]) { newValues in
                // Watch batch so loading more candidates does not reset the scroll position.
                let newHighlighted = newValues[1]
                // Test in mozc by typing mizu and space through all candidates.
                proxy.scrollTo(
                  newHighlighted,
                  anchor: newHighlighted == candidates.count - 1 ? .leading : .trailing)
              }
          }
        }

        let expandButton = VStack {
          Image(systemName: expanded ? "chevron.up" : "chevron.down").resizable()
            .aspectRatio(contentMode: .fit)
            .frame(width: iconWidth)
        }
        .frame(width: expandWidth, height: barHeight)
        .contentShape(Rectangle())
        .onTapGesture {
          expanded.toggle()
        }
        .accessibilityLabel(expanded ? Text("收起候选") : Text("展开候选"))
        .accessibilityValue(Text(verbatim: hasPreedit ? "composing" : ""))
        .accessibilityIdentifier("TinyPYExpandCandidates")

        if expanded {
          VStack(alignment: .trailing, spacing: 0) {  // trailing for collapse button
            expandButton

            let keyHeight = keyboardHeight / 4
            let keyWidth = width / 5

            Image(systemName: "arrow.up")
              .resizable()
              .aspectRatio(contentMode: .fit)
              .frame(height: keyHeight * 0.4)
              .keyProperties(
                x: 0, y: 0, width: keyWidth, height: keyHeight,
                background: getFunctionBackground(colorScheme),
                pressedBackground: getNormalBackground(colorScheme),
                foreground: scrollDisabledState.up
                  ? disabledForeground : getNormalForeground(colorScheme),
                shadow: getShadow(colorScheme),
                action: GestureAction(
                  onTap: {
                    if pendingScroll >= 0 {
                      withAnimation {
                        proxy.scrollTo(
                          max((topRow(expandedRowPitch) - 1) / 5 * 5, 0), anchor: .top)
                      }
                    } else {
                      page(inputContext, false)
                    }
                  }
                ),
                disable: scrollDisabledState.up
              )

            Image(systemName: "arrow.down")
              .resizable()
              .aspectRatio(contentMode: .fit)
              .frame(height: keyHeight * 0.4)
              .keyProperties(
                x: 0, y: 0, width: keyWidth, height: keyHeight,
                background: getFunctionBackground(colorScheme),
                pressedBackground: getNormalBackground(colorScheme),
                foreground: scrollDisabledState.down
                  ? disabledForeground : getNormalForeground(colorScheme),
                shadow: getShadow(colorScheme),
                action: GestureAction(
                  onTap: {
                    if pendingScroll >= 0 {
                      withAnimation {
                        // Clamp to the last loaded row: a row id past the end does not scroll.
                        proxy.scrollTo(
                          min(
                            (topRow(expandedRowPitch) + 1) / 5 * 5 + 5,
                            max(rowItemCount.count - 1, 0)),
                          anchor: .top)
                      }
                    } else {
                      page(inputContext, true)
                    }
                  }
                ),
                disable: scrollDisabledState.down
              )
              .accessibilityLabel(Text("下一页候选"))
              .accessibilityValue(Text(verbatim: scrollDisabledState.down ? "end" : "more"))
              .accessibilityIdentifier("TinyPYNextCandidates")

            BackspaceView(x: 0, y: 0, width: keyWidth, height: keyHeight)

            EnterView(
              x: 0, y: 0, width: keyWidth, height: keyHeight,
              label: enterLabel, cr: hasPreedit,
              disable: false, highlight: enterHighlight)
          }
        } else if showsLayerBackButton {
          LayerBackButton(width: width / 7)
        } else {
          if candidates.isEmpty {
            DismissKeyboardButton()
          } else {
            Rectangle()
              .frame(
                width: modern ? 2 / displayScale : 1,
                height: modern ? modernExpandDividerHeight : barHeight * expandDividerRatio
              )
              .foregroundStyle(dividerColor)
              .accessibilityHidden(true)
            expandButton
          }
        }
      }
    }
  }
}
