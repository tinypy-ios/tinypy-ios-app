import Foundation
import SwiftUtil

@_silgen_name("tinypy_sync_snapshots")
private func syncSnapshots(_ shared: UnsafePointer<CChar>, _ root: UnsafePointer<CChar>) -> Bool

// Invoke only in firstLoad after migration and before startKeyboardFcitx.
func prepareTinyPYSnapshots() {
  let root = appGroupData.appendingPathComponent("rime")
  let marker = root.appendingPathComponent(".tinypy-sync/requested")
  guard FileManager.default.fileExists(atPath: marker.path) else { return }
  let shared = Bundle.main.bundleURL.appendingPathComponent("share/rime-data")
  var error: NSError?
  NSFileCoordinator(filePresenter: nil).coordinate(
    writingItemAt: appGroup, options: [], error: &error
  ) { _ in
    guard FileManager.default.fileExists(atPath: marker.path) else { return }
    let ok = shared.path.withCString { path in
      root.path.withCString { syncSnapshots(path, $0) }
    }
    let failure = root.appendingPathComponent(".tinypy-sync/failed")
    if ok {
      try? FileManager.default.removeItem(at: failure)
    } else {
      try? "1".write(to: failure, atomically: true, encoding: .utf8)
      FCITX_WARN("TinyPY dictionary snapshot pending")
    }
  }
  if error != nil { FCITX_WARN("TinyPY snapshot coordination failed") }
}
