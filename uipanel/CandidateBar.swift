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

private enum CandidateCoordinateSpace: Hashable {
  case grid, strip
}

private struct CandidateViewport: PreferenceKey {
  struct Frames: Equatable {
    var content: CGRect?
    var viewport: CGSize?
    var cells: [Int: CGRect] = [:]
  }

  static let defaultValue = Frames()

  static func reduce(value: inout Frames, nextValue: () -> Frames) {
    let next = nextValue()
    value.content = next.content ?? value.content
    value.viewport = next.viewport ?? value.viewport
    value.cells.merge(next.cells) { _, latest in latest }
  }
}

private enum StripClipping: Equatable {
  case hidden
  case truncated(offset: CGFloat, width: CGFloat)
}

private func stripClipping(_ frames: CandidateViewport.Frames) -> [Int: StripClipping] {
  guard let width = frames.viewport?.width, width > 0 else { return [:] }
  let epsilon: CGFloat = 0.000_001
  var clipping: [Int: StripClipping] = [:]
  for (index, cell) in frames.cells where cell.maxX > 0 && cell.minX < width {
    if cell.width > width + epsilon {
      // Keep the scroll slot at its natural width. Fit the label into the visible part.
      let start = max(0, cell.minX)
      let visibleWidth = min(width, cell.maxX) - start
      let minimumWidth = 2 * candidateHorizontalPadding + candidateFontSize
      clipping[index] =
        visibleWidth >= minimumWidth
        ? .truncated(offset: start - cell.minX, width: visibleWidth) : .hidden
    } else if cell.maxX > width + epsilon {
      clipping[index] = .hidden
    }
  }
  return clipping
}

private struct CandidateStripScrollPhase: ViewModifier {
  @Binding var isMoving: Bool

  func body(content: Content) -> some View {
    if #available(iOS 18.0, *) {
      content.onScrollPhaseChange { _, phase in
        isMoving = phase == .interacting || phase == .decelerating || phase == .animating
      }
    } else {
      content
    }
  }
}

private func candidatePageRows(
  offset: CGFloat, contentHeight: CGFloat, viewportHeight: CGFloat,
  rowPitch: CGFloat, rowCount: Int
) -> (first: Int, up: Int?, down: Int?) {
  guard rowCount > 0, rowPitch > 0, viewportHeight > 0, contentHeight > 0 else {
    return (0, nil, nil)
  }
  let end = max(contentHeight - viewportHeight, 0)
  let position = min(max(offset, 0), end)
  let first = min(max(Int((position / rowPitch - 0.000_001).rounded(.up)), 0), rowCount - 1)
  let up = position > 1 ? max((first - 1) / 5 * 5, 0) : nil
  let down = position < end - 1 ? min((first / 5 + 1) * 5, rowCount - 1) : nil
  return (first, up, down)
}

// Rows and candidates live in one scroll view, and every candidate carries the revision
// number as its id. A bare row number equals that revision now and then (an Int and a UInt64
// of the same value are the same id), and the scroll then has two targets.
private func candidateRowID(_ row: Int) -> String {
  "row-\(row)"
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
  @State private var gridContent = CGRect.zero
  @State private var clippedStripCells: [Int: StripClipping] = [:]
  @State private var stripIsMoving = false

  private func loadMoreCandidates(_ start: Int, _ count: Int) {
    if pendingScroll < start {
      pendingScroll = start
      scroll(inputContext, revision, Int32(start), Int32(count))
    }
  }

  private func compactCandidate(_ candidate: CandidateEntry, index: Int, height: CGFloat)
    -> CandidateView
  {
    CandidateView(
      candidate: candidate, inputContext: inputContext,
      revision: revision, index: index, highlighted: highlighted,
      height: height, expanded: false, minimumWidth: nil)
  }

  private func compactStrip(width: CGFloat, height: CGFloat, inset: CGFloat, proxy: ScrollViewProxy)
    -> some View
  {
    ScrollView(.horizontal) {
      // LazyHStack triggers onAppear only when a candidate scrolls into view.
      LazyHStack(spacing: candidateGap) {
        ForEach(Array(candidates.enumerated()), id: \.offset) { index, candidate in
          let clipping = stripIsMoving ? nil : clippedStripCells[index]
          compactCandidate(candidate, index: index, height: height)
            .minimumScaleFactor(index == 0 ? 0.5 : 1)
            .frame(maxWidth: index == 0 ? width : nil)
            .opacity(clipping == nil ? 1 : 0)
            .allowsHitTesting(clipping == nil)
            .accessibilityHidden(clipping != nil)
            .overlay(alignment: .leading) {
              if case .truncated(let offset, let width)? = clipping {
                compactCandidate(candidate, index: index, height: height)
                  .lineLimit(1)
                  .truncationMode(.tail)
                  .minimumScaleFactor(0.5)
                  .frame(width: width)
                  .padding(.leading, offset)
              }
            }
            .background {
              GeometryReader { geometry in
                let rect = geometry.frame(in: .named(CandidateCoordinateSpace.strip))
                Color.clear.preference(
                  key: CandidateViewport.self, value: .init(cells: [index: rect]))
              }
            }
            .onAppear {
              if pendingScroll >= 0 && !scrollEnd
                && index == candidates.count - candidateCountInRow
              {
                loadMoreCandidates(candidates.count, candidateCountInRow)
              }
            }
        }
      }
      .frame(height: height)
      // Re-render so the first candidate exists when scrolling back to it.
      .id(batch)
    }
    .frame(width: candidates.isEmpty && !showsLayerBackButton ? nil : width)
    .background {
      GeometryReader { geometry in
        Color.clear.preference(key: CandidateViewport.self, value: .init(viewport: geometry.size))
      }
    }
    .coordinateSpace(name: CandidateCoordinateSpace.strip)
    .onPreferenceChange(CandidateViewport.self) { frames in
      let clipping = stripClipping(frames)
      if clippedStripCells != clipping {
        clippedStripCells = clipping
      }
    }
    .modifier(CandidateStripScrollPhase(isMoving: $stripIsMoving))
    .onDisappear { stripIsMoving = false }
    .scrollIndicators(.hidden)
    .padding(.leading, inset)
    .onChange(of: [batch, highlighted]) { newValues in
      // Watch batch so loading more candidates does not reset the scroll position.
      let newHighlighted = newValues[1]
      // Test in mozc by typing mizu and space through all candidates.
      proxy.scrollTo(
        newHighlighted,
        anchor: newHighlighted == candidates.count - 1 ? .leading : .trailing)
    }
  }

  var body: some View {
    let barHeight = getBarHeight(totalHeight)
    let keyboardHeight = getKeyboardHeight(totalHeight)
    let modern = usesModernPhoneLayout
    // The divider keeps its iOS 26 hairline and dark-mode color when the phone turns sideways.
    let modernStyle = usesModernPhoneKeycapStyle
    let dividerColor = modernStyle ? modernCandidateDividerColor(colorScheme) : expandDividerColor
    let hasAuxPreedit = !auxUp.isEmpty || !preedit.isEmpty
    // Apple's landscape strip has the portrait chevron, divider and button width (16, 34 and
    // 45 pt measured on iPhone 17e, 17 and 18 Pro Max), so these follow the keycap style and
    // not the portrait-only layout.
    let compactPreedit = modernStyle && !expanded
    let preeditHeight: CGFloat = compactPreedit ? 11 : barHeight * auxPreeditRatio
    let expandWidth =
      modernStyle && !expanded ? modernExpandButtonWidth : barHeight * expandButtonRatio
    let iconWidth = modernStyle && !expanded ? modernExpandIconWidth : barHeight * expandIconRatio
    let barHeightExcludePreedit = hasAuxPreedit ? barHeight - preeditHeight : barHeight
    let marginTop = max((5 * barHeightExcludePreedit - keyboardHeight) / 11, 0)
    let paddingBottom = max((keyboardHeight - 5 * barHeightExcludePreedit) / 6, 0)
    let expandedListHeight = barHeightExcludePreedit + keyboardHeight - marginTop
    let expandedCandidateHeight = expandedListHeight / 6 - paddingBottom
    let expandedRowPitch = expandedListHeight / 6
    let pageRows = candidatePageRows(
      offset: -gridContent.minY, contentHeight: gridContent.height,
      viewportHeight: expandedListHeight, rowPitch: expandedRowPitch, rowCount: rowItemCount.count)
    let isBulk = pendingScroll >= 0
    let upDisabled = isBulk ? pageRows.up == nil : !hasPrev
    let downDisabled = isBulk ? pageRows.down == nil && scrollEnd : !hasNext
    let expandedListWidth = width * 4 / 5
    let tabActionColumnWidth = expandedListWidth / 6
    let candidateListWidth =
      tabActions.isEmpty ? expandedListWidth : expandedListWidth - tabActionColumnWidth
    let stripInset = modern ? modernPhoneKeySideInset + 3 : columnGap / 2
    let dividerWidth = modernStyle ? 2 / displayScale : 1
    let stripAccessoryWidth = showsLayerBackButton ? width / 7 : expandWidth + dividerWidth
    let stripWidth = max(1, width - stripInset - stripAccessoryWidth)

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
                    }
                    .padding(.bottom, paddingBottom)
                    .id(candidateRowID(row))
                    .onAppear {
                      if isBulk && !scrollEnd && row == max(rowItemCount.count - 5, 0) {
                        loadMoreCandidates(candidates.count, candidateCountInScreen)
                      }
                    }
                  }
                }
                .background {
                  GeometryReader { geometry in
                    let rect = geometry.frame(in: .named(CandidateCoordinateSpace.grid))
                    Color.clear.preference(
                      key: CandidateViewport.self, value: .init(content: rect))
                  }
                }
              }.frame(width: candidateListWidth, height: expandedListHeight)
                .coordinateSpace(name: CandidateCoordinateSpace.grid)
                .scrollIndicators(.hidden)  // Hide scroll bar as native keyboard.
                .onChange(of: batch) { _ in
                  proxy.scrollTo(candidateRowID(0), anchor: .top)
                }
                .onPreferenceChange(CandidateViewport.self) { frames in
                  gridContent = frames.content ?? .zero
                }
            }
          } else {
            compactStrip(
              width: stripWidth, height: barHeightExcludePreedit, inset: stripInset, proxy: proxy)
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
                foreground: upDisabled
                  ? disabledForeground : getNormalForeground(colorScheme),
                shadow: getShadow(colorScheme),
                action: GestureAction(
                  onTap: {
                    if isBulk {
                      if let row = pageRows.up {
                        withAnimation { proxy.scrollTo(candidateRowID(row), anchor: .top) }
                      }
                    } else {
                      page(inputContext, false)
                    }
                  }
                ),
                disable: upDisabled
              )

            Image(systemName: "arrow.down")
              .resizable()
              .aspectRatio(contentMode: .fit)
              .frame(height: keyHeight * 0.4)
              .keyProperties(
                x: 0, y: 0, width: keyWidth, height: keyHeight,
                background: getFunctionBackground(colorScheme),
                pressedBackground: getNormalBackground(colorScheme),
                foreground: downDisabled
                  ? disabledForeground : getNormalForeground(colorScheme),
                shadow: getShadow(colorScheme),
                action: GestureAction(
                  onTap: {
                    if isBulk {
                      if let row = pageRows.down {
                        withAnimation { proxy.scrollTo(candidateRowID(row), anchor: .top) }
                      } else if !scrollEnd {
                        loadMoreCandidates(candidates.count, candidateCountInScreen)
                      }
                    } else {
                      page(inputContext, true)
                    }
                  }
                ),
                disable: downDisabled
              )
              .accessibilityLabel(Text("下一页候选"))
              .accessibilityValue(Text(verbatim: downDisabled ? "end" : "more"))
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
                width: dividerWidth,
                height: modernStyle ? modernExpandDividerHeight : barHeight * expandDividerRatio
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
