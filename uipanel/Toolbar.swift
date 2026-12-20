import SwiftUI
import UIPanel

struct UndoButton: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.totalHeight) var totalHeight
  @ObservedObject var viewModel = vm

  var body: some View {
    Button {
      client.undo()
    } label: {
      Image(systemName: "arrow.uturn.backward")
        .foregroundColor(
          viewModel.canUndo ? getNormalForeground(colorScheme) : disabledForeground
        )
        .frame(width: getBarHeight(totalHeight), height: getBarHeight(totalHeight))
    }.disabled(!viewModel.canUndo)
  }
}

struct RedoButton: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.totalHeight) var totalHeight
  @ObservedObject var viewModel = vm

  var body: some View {
    Button {
      client.redo()
    } label: {
      Image(systemName: "arrow.uturn.forward")
        .foregroundColor(
          viewModel.canRedo ? getNormalForeground(colorScheme) : disabledForeground
        )
        .frame(width: getBarHeight(totalHeight), height: getBarHeight(totalHeight))
    }.disabled(!viewModel.canRedo)
  }
}

struct EditorButton: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.totalHeight) var totalHeight

  var body: some View {
    Button {
      vm.setDisplayMode(.edit)
    } label: {
      Image(systemName: "character.cursor.ibeam")
        .foregroundColor(getNormalForeground(colorScheme))
        .frame(width: getBarHeight(totalHeight), height: getBarHeight(totalHeight))
    }
  }
}

struct ClipboardButton: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.totalHeight) var totalHeight

  var body: some View {
    Button {
      vm.setDisplayMode(.clipboard)
    } label: {
      Image(systemName: "doc.on.clipboard")
        .foregroundColor(getNormalForeground(colorScheme))
        .frame(width: getBarHeight(totalHeight), height: getBarHeight(totalHeight))
    }
  }
}

struct StatusAreaButton: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.totalHeight) var totalHeight

  var body: some View {
    Button {
      vm.setDisplayMode(.statusArea)
    } label: {
      Image(systemName: "ellipsis")
        .foregroundColor(getNormalForeground(colorScheme))
        .frame(width: getBarHeight(totalHeight), height: getBarHeight(totalHeight))
    }
  }
}

struct DismissKeyboardButton: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.totalHeight) var totalHeight

  var body: some View {
    let barHeight = getBarHeight(totalHeight)
    Button {
      client.dismissKeyboard()
    } label: {
      Image(systemName: "keyboard.chevron.compact.down").resizable()
        .foregroundColor(getNormalForeground(colorScheme))
        .aspectRatio(contentMode: .fit).frame(width: barHeight * expandIconRatio)
        .frame(width: barHeight * expandButtonRatio, height: barHeight)
    }
    .accessibilityLabel(Text("收起键盘"))
    .accessibilityIdentifier("TinyPYDismissKeyboard")
  }
}

struct ToolbarButtons: View {
  let width: CGFloat

  var body: some View {
    let itemWidth = width / 7
    HStack(spacing: 0) {
      UndoButton().frame(width: itemWidth)
      RedoButton().frame(width: itemWidth)
      EditorButton().frame(width: itemWidth)
      ClipboardButton().frame(width: itemWidth)
      StatusAreaButton().frame(width: itemWidth)
      DismissKeyboardButton().frame(width: itemWidth)
    }.frame(width: itemWidth * 6)
  }
}

struct LayerBackButton: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.totalHeight) var totalHeight
  let width: CGFloat
  var height: CGFloat? = nil

  var body: some View {
    Button {
      vm.popDisplayMode()
    } label: {
      Image(systemName: "arrow.backward")
        .foregroundColor(getNormalForeground(colorScheme))
        .frame(width: width, height: height ?? getBarHeight(totalHeight))
    }
    .accessibilityLabel(Text("返回"))
    .accessibilityIdentifier("TinyPYLayerBack")
  }
}

struct ToolbarView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.totalHeight) var totalHeight
  @ObservedObject private var viewModel = vm
  let width: CGFloat
  var showsBackButton = false

  var body: some View {
    Group {
      if viewModel.showsKeyboardToolbar {
        buttons
          .onAppear { viewModel.refreshClipboardSuggestion() }
      } else {
        Color.clear
          .accessibilityHidden(true)
          .allowsHitTesting(false)
      }
    }
    .frame(width: width, height: getBarHeight(totalHeight))
  }

  private var buttons: some View {
    HStack(spacing: 0) {
      if showsBackButton {
        LayerBackButton(width: width / 7)
      } else if viewModel.clipboardSuggestionText != nil {
        Button {
          viewModel.dismissClipboardSuggestion()
        } label: {
          Image(systemName: "xmark")
            .foregroundColor(getNormalForeground(colorScheme))
            .frame(width: width / 7, height: getBarHeight(totalHeight))
        }
        .accessibilityIdentifier("ShowToolbar")
      } else if let action = viewModel.scriptAction {
        let simplified = action.desc == "简 → 繁"
        Button {
          activateStatusAreaAction(viewModel.inputContext, action.id)
        } label: {
          Text(simplified ? "简" : "繁")
            .foregroundColor(getNormalForeground(colorScheme))
            .frame(width: width / 7, height: getBarHeight(totalHeight))
            .contentShape(Rectangle())
        }
        .accessibilityLabel(Text(simplified ? "切换到繁体" : "切换到简体"))
        .accessibilityIdentifier("TinyPYScriptToggle")
      } else {
        Spacer().frame(width: width / 7)
      }
      if let text = viewModel.clipboardSuggestionText {
        Button {
          viewModel.pasteClipboardSuggestion()
        } label: {
          HStack(spacing: 4) {
            Image(systemName: "doc.on.clipboard")
            Text(String(text.prefix(42)))
              .lineLimit(1)
              .truncationMode(.tail)
          }
          .foregroundColor(getNormalForeground(colorScheme))
          .padding(.horizontal, 8)
          .frame(width: width * 5 / 7, height: getBarHeight(totalHeight))
        }
        .accessibilityIdentifier("ClipboardSuggestion")
        .disabled(viewModel.showMenu)
        DismissKeyboardButton().frame(width: width / 7)
      } else {
        ToolbarButtons(width: width)
      }
    }
  }
}
