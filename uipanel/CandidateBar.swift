import Foundation
import SwiftUI
import UIPanel

// ExpandedGlossTruncation start
let expandedCandidateLeadingPadding: CGFloat = 12
let expandedCandidateTrailingPadding: CGFloat = 8

func expandedCandidateGlossBudget(_ cellWidth: CGFloat) -> CGFloat {
  max(0, cellWidth - expandedCandidateLeadingPadding - expandedCandidateTrailingPadding)
}

func truncateExpandedGloss(
  _ raw: String,
  width: CGFloat,
  measure: (String) -> CGFloat
) -> String {
  guard !raw.isEmpty, width > 0 else { return "" }
  let senses = raw.components(separatedBy: " / ").prefix(2)
  let dual = senses.joined(separator: " / ")
  if measure(dual) <= width { return dual }
  let first = senses.first ?? ""
  if measure(first) <= width { return first }
  var prefix = ""
  var wordCount = 0
  // enumerateSubstrings takes an escaping closure on SDK 27.1; measure only runs during the call.
  withoutActuallyEscaping(measure) { measureWord in
    first.enumerateSubstrings(in: first.startIndex..<first.endIndex, options: .byWords) {
      _, range, _, stop in
      let next = String(first[..<range.upperBound])
      if measureWord(next + "…") <= width {
        prefix = next
        wordCount += 1
      } else {
        stop = true
      }
    }
  }
  let trimmed = prefix.trimmingCharacters(in: .whitespaces)
  if !trimmed.isEmpty, wordCount > 1 || !first.hasPrefix(trimmed + ".") {
    return trimmed + "…"
  }
  var clipped = ""
  for character in first {
    let next = clipped + String(character)
    if measure(next + "…") <= width {
      clipped = next
    } else {
      break
    }
  }
  let clippedTrimmed = clipped.trimmingCharacters(in: .whitespaces)
  return clippedTrimmed.isEmpty ? "" : clippedTrimmed + "…"
}
// ExpandedGlossTruncation end

let auxPreeditRatio = 0.32  // Same with fcitx5-keyboard-web
let candidateCountInRow = 10
let candidateCountInScreen = 36
let expandIconRatio = 0.3
let expandButtonRatio = 0.8
private let expandWidth: CGFloat = 44
private let stripTrailingGap: CGFloat = 4
// The page step and the cell height must stay equal; 50 pt rows misaligned the last page.
private let expandedRowHeight: CGFloat = 44

private func expandedCandidateViewportHeight(_ keyboardHeight: CGFloat) -> CGFloat {
  max(0, (keyboardHeight / expandedRowHeight).rounded(.down)) * expandedRowHeight
}

@available(iOS 17.0, *)
private struct CandidateRowScrollBehavior: ScrollTargetBehavior {
  func updateTarget(_ target: inout ScrollTarget, context: TargetContext) {
    let offset = (target.rect.minY / expandedRowHeight).rounded() * expandedRowHeight
    let bottom = max(0, context.contentSize.height - context.containerSize.height)
    target.rect.origin.y = min(max(0, offset), bottom)
  }
}

private enum CandidateCoordinateSpace: Hashable {
  case grid, strip
}

private struct CandidateStripViewport: PreferenceKey {
  struct Frames: Equatable, Sendable {
    var cells: [Int: CGRect] = [:]
  }

  static let defaultValue = Frames()

  static func reduce(value: inout Frames, nextValue: () -> Frames) {
    value.cells.merge(nextValue().cells) { _, latest in latest }
  }
}

private struct CandidateGridViewport: PreferenceKey {
  static let defaultValue: CGRect? = nil

  static func reduce(value: inout CGRect?, nextValue: () -> CGRect?) {
    value = nextValue() ?? value
  }
}

private struct GridScrollMetrics: Equatable, Sendable {
  let offset: Int

  static let zero = Self(offset: 0)
}

private func roundedScrollPoints(_ value: CGFloat) -> Int {
  guard value.isFinite else { return 0 }
  return Int(min(max(value, 0), 1_000_000).rounded())
}

private func firstStripWidths(_ candidates: [CandidateEntry], width: CGFloat) -> [CGFloat] {
  var widths: [CGFloat] = []
  var remaining = width
  for candidate in candidates {
    let cell = compactCandidateWidths(candidate)
    guard cell.minimum <= remaining else { break }
    let width = min(cell.ideal, remaining)
    widths.append(width)
    remaining -= width + candidateGap
  }
  return widths
}

// ExpandedGridSlots start
private struct ExpandedCell {
  let index: Int
  let span: Int
}

// One slot per column. Only the leading slot owns a view and its original candidate index.
private func expandedGridSlots(
  _ entries: ArraySlice<CandidateEntry>, width: CGFloat, columns: Int,
  measure: (CandidateEntry) -> CGFloat
) -> [ExpandedCell?] {
  guard columns > 0, width > 0 else { return [] }
  let unit = width / CGFloat(columns)
  var slots: [ExpandedCell?] = []
  for index in entries.indices {
    let required = measure(entries[index])
    var span = 1
    while span < columns && required > expandedCandidateGlossBudget(unit * CGFloat(span)) {
      span += 1
    }
    let remaining = columns - slots.count % columns
    if span > remaining {
      slots.append(contentsOf: repeatElement(nil, count: remaining))
    }
    slots.append(ExpandedCell(index: index, span: span))
    slots.append(contentsOf: repeatElement(nil, count: span - 1))
  }
  while !slots.count.isMultiple(of: columns) {
    slots.append(nil)
  }
  return slots
}
// ExpandedGridSlots end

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
  let step = max(1, min(5, Int(viewportHeight / rowPitch)))
  let up = position > 1 ? max((first - 1) / step * step, 0) : nil
  let down = position < end - 1 ? min((first / step + 1) * step, rowCount - 1) : nil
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
  @State private var gridMetrics = GridScrollMetrics.zero
  @State private var partialCells: Set<Int> = []

  private func updateGridMetrics(_ next: GridScrollMetrics) {
    if next != gridMetrics {
      gridMetrics = next
    }
  }

  private func loadMoreCandidates(_ start: Int, _ count: Int) {
    if pendingScroll < start {
      pendingScroll = start
      scroll(inputContext, revision, Int32(start), Int32(count))
    }
  }

  private func compactStrip(
    width: CGFloat, height: CGFloat, inset: CGFloat, widths: [CGFloat], proxy: ScrollViewProxy
  ) -> some View {
    ScrollView(.horizontal) {
      LazyHStack(spacing: candidateGap) {
        ForEach(0..<(expanded ? widths.count : candidates.count), id: \.self) { index in
          let cellWidth =
            index < widths.count ? widths[index] : compactCandidateWidths(candidates[index]).ideal
          let hidden = partialCells.contains(index) || cellWidth > width
          CandidateView(
            candidate: candidates[index], inputContext: inputContext, revision: revision,
            index: index, highlighted: highlighted, height: height, expanded: false,
            cellWidth: cellWidth
          )
          .opacity(hidden ? 0 : 1)
          .allowsHitTesting(!hidden)
          .accessibilityHidden(hidden)
          .background {
            if !expanded {
              GeometryReader { geometry in
                let rect = geometry.frame(in: .named(CandidateCoordinateSpace.strip))
                Color.clear.preference(
                  key: CandidateStripViewport.self, value: .init(cells: [index: rect])
                )
              }
            }
          }
          .onAppear {
            if pendingScroll >= 0 && !scrollEnd && index == candidates.count - candidateCountInRow {
              loadMoreCandidates(candidates.count, candidateCountInRow)
            }
          }
        }
      }
      .frame(height: height)
      .id(batch)
    }
    .frame(width: candidates.isEmpty && !showsLayerBackButton ? nil : width, height: height)
    .coordinateSpace(name: CandidateCoordinateSpace.strip)
    .onPreferenceChange(CandidateStripViewport.self) { frames in
      let next: Set<Int> =
        expanded
        ? []
        : Set(
          frames.cells.compactMap { index, cell in
            cell.minX < -0.001 || cell.maxX > width + 0.001 ? index : nil
          }
        )
      if next != partialCells {
        partialCells = next
      }
    }
    .scrollIndicators(.hidden)
    .padding(.leading, inset)
    .onChange(of: [batch, highlighted]) { newValues in
      guard !expanded else { return }
      let newHighlighted = newValues[1]
      proxy.scrollTo(
        newHighlighted,
        anchor: newHighlighted == candidates.count - 1 ? .leading : .trailing)
    }
    .id(expanded)
  }

  @ViewBuilder
  private func expandedGrid(
    width: CGFloat, height: CGFloat, first: Int, columns: Int,
    slots: [ExpandedCell?], proxy: ScrollViewProxy
  ) -> some View {
    let rows = slots.count / columns
    let cellWidth = width / CGFloat(columns)
    let gridRows = LazyVStack(alignment: .leading, spacing: 0) {
      ForEach(0..<rows, id: \.self) { row in
        HStack(spacing: 0) {
          ForEach(0..<columns, id: \.self) { column in
            let index = first + row * columns + column
            if let cell = slots[index - first] {
              let index = cell.index
              CandidateView(
                candidate: candidates[index], inputContext: inputContext, revision: revision,
                index: index, highlighted: highlighted, height: expandedRowHeight, expanded: true,
                cellWidth: cellWidth * CGFloat(cell.span)
              )
              .id(revision)
            }
          }
        }
        .frame(width: width, height: expandedRowHeight, alignment: .leading)
        .overlay(alignment: .bottom) {
          if row < rows - 1 {
            Rectangle().fill(candidateRowDividerColor(colorScheme))
              .frame(height: 0.5).padding(.horizontal, 8)
          }
        }
        .id(candidateRowID(row))
        .onAppear {
          if pendingScroll >= 0 && !scrollEnd && row == max(rows - 5, 0) {
            loadMoreCandidates(candidates.count, candidateCountInScreen)
          }
        }
      }
    }
    Group {
      if #available(iOS 18.0, *) {
        ScrollView(.vertical) {
          gridRows
        }
        .onScrollGeometryChange(for: GridScrollMetrics.self) { geometry in
          GridScrollMetrics(
            offset: roundedScrollPoints(geometry.contentOffset.y + geometry.contentInsets.top))
        } action: { _, newValue in
          updateGridMetrics(newValue)
        }
        .scrollTargetBehavior(CandidateRowScrollBehavior())
      } else {
        let scroll = ScrollView(.vertical) {
          gridRows
            .background {
              GeometryReader { geometry in
                let rect = geometry.frame(in: .named(CandidateCoordinateSpace.grid))
                Color.clear.preference(key: CandidateGridViewport.self, value: rect)
              }
            }
        }
        .coordinateSpace(name: CandidateCoordinateSpace.grid)
        .onPreferenceChange(CandidateGridViewport.self) { rect in
          let offset = roundedScrollPoints(-(rect?.minY ?? 0))
          updateGridMetrics(GridScrollMetrics(offset: offset))
        }
        if #available(iOS 17.0, *) {
          scroll.scrollTargetBehavior(CandidateRowScrollBehavior())
        } else {
          scroll
        }
      }
    }
    .frame(width: width, height: height)
    .scrollIndicators(.hidden)
    .onChange(of: batch) { _ in
      if gridMetrics != .zero {
        gridMetrics = .zero
      }
      proxy.scrollTo(candidateRowID(0), anchor: .top)
    }
  }

  private func pageControls(
    keyWidth: CGFloat, keyHeight: CGFloat, pageRows: (first: Int, up: Int?, down: Int?),
    proxy: ScrollViewProxy
  ) -> some View {
    let isBulk = pendingScroll >= 0
    let upDisabled = isBulk ? pageRows.up == nil : !hasPrev
    let downDisabled = isBulk ? pageRows.down == nil && scrollEnd : !hasNext
    return VStack(spacing: 0) {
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
  }

  var body: some View {
    let barHeight = getBarHeight(totalHeight)
    let keyboardHeight = getKeyboardHeight(totalHeight)
    let gridHeight = expandedCandidateViewportHeight(keyboardHeight)
    let hasAuxPreedit = !auxUp.isEmpty || !preedit.isEmpty
    let compactPreedit = usesModernPhoneKeycapStyle
    let preeditHeight: CGFloat = compactPreedit ? 11 : barHeight * auxPreeditRatio
    let stripHeight = hasAuxPreedit ? barHeight - preeditHeight : barHeight
    let stripInset = usesModernPhoneLayout ? modernPhoneKeySideInset + 3 : columnGap / 2
    let accessoryWidth = showsLayerBackButton && !expanded ? width / 7 : expandWidth
    let stripWidth = max(1, width - stripInset - stripTrailingGap - accessoryWidth)
    let widths = firstStripWidths(candidates, width: stripWidth)
    let actionWidth = width >= 430 ? min(width / 5, width - 4 * 96) : width / 5
    let tabWidth = tabActions.isEmpty ? 0 : (width - actionWidth) / 6
    let gridWidth = width - actionWidth - tabWidth
    let columns = candidateGridColumns(gridWidth)
    let slots =
      expanded
      ? expandedGridSlots(
        candidates.dropFirst(widths.count), width: gridWidth, columns: columns,
        measure: expandedCandidateWidth)
      : []
    let rows = slots.count / columns
    let gridContentHeight = CGFloat(rows) * expandedRowHeight
    let pageRows = candidatePageRows(
      offset: CGFloat(gridMetrics.offset), contentHeight: gridContentHeight,
      viewportHeight: gridHeight, rowPitch: expandedRowHeight, rowCount: rows)

    return ScrollViewReader { proxy in
      VStack(spacing: 0) {
        HStack(spacing: stripTrailingGap) {
          VStack(alignment: .leading, spacing: 0) {
            if hasAuxPreedit {
              Text(auxUp + preeditWithCaret(preedit, caret))
                .font(.system(size: compactPreedit ? 9 : preeditFontSize))
                .lineLimit(compactPreedit ? 1 : nil)
                .frame(height: preeditHeight)
                .padding(.leading, 4)
            }
            compactStrip(
              width: stripWidth, height: stripHeight, inset: stripInset, widths: widths,
              proxy: proxy)
          }
          if showsLayerBackButton && !expanded {
            LayerBackButton(width: width / 7)
          } else if candidates.isEmpty || (!hasPreedit && !expanded) {
            DismissKeyboardButton()
          } else {
            Button {
              let next = !expanded
              logLatency(
                "candidates_expand_toggled",
                fields: "expanded=\(next ? 1 : 0) count=\(candidates.count)"
              )
              if gridMetrics != .zero {
                gridMetrics = .zero
              }
              if next && !partialCells.isEmpty {
                partialCells = []
              }
              expanded = next
            } label: {
              Image(systemName: expanded ? "chevron.up" : "chevron.down")
                .font(.system(size: 17, weight: .medium))
                .foregroundStyle(.primary)
                .frame(width: expandWidth, height: barHeight)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(expanded ? Text("收起候选") : Text("展开候选"))
            .accessibilityValue(Text(verbatim: hasPreedit ? "composing" : ""))
            .accessibilityIdentifier("TinyPYExpandCandidates")
          }
        }
        if expanded {
          HStack(alignment: .top, spacing: 0) {
            if !tabActions.isEmpty {
              CandidateTabActionColumnView(
                inputContext: inputContext, actions: tabActions, width: tabWidth,
                actionHeight: 44, paddingBottom: 0, height: keyboardHeight)
            }
            expandedGrid(
              width: gridWidth, height: gridHeight, first: widths.count, columns: columns,
              slots: slots, proxy: proxy)
            pageControls(
              keyWidth: actionWidth, keyHeight: keyboardHeight / 4, pageRows: pageRows,
              proxy: proxy)
          }
        }
      }
    }
  }
}
