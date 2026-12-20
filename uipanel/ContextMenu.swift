import SwiftUI

func getBackground(_ colorScheme: ColorScheme) -> Color {
  return colorScheme == .dark ? darkBackground : lightBackground
}

struct MenuItem: Identifiable {
  let id = UUID()
  let text: String
  let accessibilityIdentifier: String?
  let anchorInGlobalSpace: Bool
  let action: () -> Void

  init(
    text: String, accessibilityIdentifier: String? = nil, anchorInGlobalSpace: Bool = false,
    action: @escaping () -> Void
  ) {
    self.text = text
    self.accessibilityIdentifier = accessibilityIdentifier
    self.anchorInGlobalSpace = anchorInGlobalSpace
    self.action = action
  }
}

private struct CompactMenuLayout: Layout {
  let anchor: CGRect
  let containerSize: CGSize
  let deleteCallout: Bool

  func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
    containerSize
  }

  func placeSubviews(
    in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()
  ) {
    guard let menu = subviews.first else { return }
    let width = min(menu.sizeThatFits(.unspecified).width, max(0, bounds.width - 8))
    let menuProposal = ProposedViewSize(width: width, height: nil)
    let size = menu.sizeThatFits(menuProposal)
    let leading = min(max(anchor.midX - size.width / 2, 4), max(4, bounds.width - size.width - 4))
    let above = anchor.minY - size.height
    let preferredTop =
      deleteCallout
      ? (above >= 15 ? above - 15 : anchor.maxY + 15)
      : (anchor.midY > bounds.height / 2 ? above : anchor.maxY)
    let top = max(0, min(preferredTop, bounds.height - size.height))
    menu.place(
      at: CGPoint(x: bounds.minX + leading, y: bounds.minY + top), anchor: .topLeading,
      proposal: menuProposal)
  }
}

struct ContextMenuOverlay: View {
  @Environment(\.colorScheme) var colorScheme
  let items: [MenuItem]
  let frame: CGRect
  let containerSize: CGSize
  let onDismiss: () -> Void

  @State private var menuSize: CGSize = .zero
  @State private var adjustedPosition: CGPoint = .zero
  @State private var hasScroll = false

  var body: some View {
    let deleteCallout = items.contains { $0.accessibilityIdentifier == "TinyPYDeleteWord" }
    ZStack {
      Color.black.opacity(deleteCallout ? 0 : 0.2)
        .ignoresSafeArea()
        .contentShape(Rectangle())
        .onTapGesture {
          logLatency("menu_dismissed", fields: "reason=backdrop")
          hasScroll = false
          onDismiss()
        }

      let compact = items.count == 1
      let menu = VStack {
        ForEach(items) { item in
          Button {
            logLatency("menu_dismissed", fields: "reason=action")
            item.action()
            onDismiss()
          } label: {
            Text(verbatim: item.text)
              .font(deleteCallout ? .system(size: 15) : .body)
              .foregroundColor(getNormalForeground(colorScheme))
              .lineLimit(compact ? 2 : nil)
              .padding(.horizontal, compact ? 12 : 0)
              .padding(.vertical, compact ? 0 : 8)
              .frame(
                minWidth: compact ? nil : 0,
                maxWidth: compact ? nil : containerSize.width * 0.6,
                minHeight: compact ? 36 : nil
              )
              .contentShape(Rectangle())
          }
          .accessibilityLabel(Text(verbatim: item.text))
          .accessibilityIdentifier(item.accessibilityIdentifier ?? item.text)
        }
      }

      let background = getNormalBackground(colorScheme).blend(with: getBackground(colorScheme))

      if compact || deleteCallout, let item = items.first {
        GeometryReader { geometry in
          // The other anchors are global frames of a view at the window origin, which the
          // Duo's top gap moves down.
          let origin =
            item.anchorInGlobalSpace
            ? geometry.frame(in: .global).origin : CGPoint(x: 0, y: keyboardTopGap)
          CompactMenuLayout(
            anchor: frame.offsetBy(dx: -origin.x, dy: -origin.y), containerSize: geometry.size,
            deleteCallout: deleteCallout
          ) {
            if deleteCallout {
              menu.background(.regularMaterial).cornerRadius(8).shadow(radius: 4)
            } else {
              menu.background(background).cornerRadius(8).shadow(radius: 4)
            }
          }
        }
      } else if hasScroll {
        ScrollView {
          menu.background(background)
        }.cornerRadius(8)
          .shadow(radius: 4)
          .position(adjustedPosition)
      } else {
        menu.background(
          GeometryReader { geometry in
            background
              .onAppear {
                menuSize = geometry.size
                adjustedPosition = adjustPosition()
              }
          }
        ).cornerRadius(8)
          .shadow(radius: 4)
          .position(adjustedPosition)
      }
    }
  }

  private func adjustPosition() -> CGPoint {
    let x = max(min(frame.minX, containerSize.width - menuSize.width), 0)
    var y = frame.maxY

    // First step: place it above or below the target element.
    if frame.midY > containerSize.height / 2 {
      y = frame.minY - menuSize.height
    }
    // Next step: adjust the bottom position if it exceeds the container.
    // Final step: adjust the top position if it exceeds the container.
    y = max(min(containerSize.height - menuSize.height, y), 0)
    if menuSize.height > containerSize.height {
      hasScroll = true
    }
    return CGPoint(
      x: x + menuSize.width / 2, y: y + min(containerSize.height, menuSize.height) / 2)
  }
}

// To get element frame on long press.
struct LongPressMeasureModifier: ViewModifier {
  var onTap: (() -> Void)? = nil
  let onPressingChanged: ((Bool) -> Void)?
  let getMenuItems: () -> [MenuItem]
  @State private var showMeasurement = false

  func body(content: Content) -> some View {
    ZStack {
      if let onTap {
        // Tap and hold from one finger-tap gesture (see FingerTapModifier).
        content.onFingerTap(
          onPressingChanged: onPressingChanged,
          onLongPress: {
            showMeasurement = true
          }, perform: onTap)
      } else {
        content
          .onLongPressGesture(
            perform: {
              showMeasurement = true
            }, onPressingChanged: onPressingChanged)
      }

      if showMeasurement {
        GeometryReader { geometry in
          Color.clear
            .onAppear {
              let frame = geometry.frame(in: .global)
              let items = getMenuItems()
              showMeasurement = false
              if items.isEmpty {
                return
              }
              vm.showContextMenu(frame, items)
            }
        }
      }
    }
  }
}

extension View {
  func onContextMenu(
    onPressingChanged: ((Bool) -> Void)? = nil, _ getMenuItems: @escaping () -> [MenuItem]
  ) -> some View {
    self.modifier(
      LongPressMeasureModifier(onPressingChanged: onPressingChanged, getMenuItems: getMenuItems))
  }

  // A tap that acts, and a hold that opens the menu, from one finger-tap gesture.
  func onTapAndContextMenu(
    onTap: @escaping () -> Void, onPressingChanged: ((Bool) -> Void)? = nil,
    _ getMenuItems: @escaping () -> [MenuItem]
  ) -> some View {
    self.modifier(
      LongPressMeasureModifier(
        onTap: onTap, onPressingChanged: onPressingChanged, getMenuItems: getMenuItems))
  }
}
