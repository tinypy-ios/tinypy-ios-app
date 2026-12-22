import Foundation

/// Keeps iOS from suspending the extension while the engine still holds the word store.
///
/// The engine opens the user's word store (LevelDB, with a file lock in the App Group) and closes
/// it only when the last input context is gone, after the slower parts of the session have been
/// freed. When the host app is force-closed, iOS suspended the keyboard in the middle of that and
/// killed it for the lock (0xDEAD10CC): 7 crash records on an iPhone Duo on 2026-12-22, every one
/// of them inside `RimeDestroySession`.
///
/// One object serves one stay of the keyboard: from its appearance until the engine has let go or
/// the keyboard appears again.
final class EngineRelease: @unchecked Sendable {
  typealias Activity = @Sendable (_ expired: Bool) -> Void
  typealias Done = @convention(c) (UnsafeMutableRawPointer?) -> Void

  private final class Hold: @unchecked Sendable {
    // Guarded by EngineRelease.condition.
    var expired = false
  }

  private let condition = NSCondition()
  // Guarded by `condition`.
  private var over = false
  private var tearingDown = false
  private var last: (@MainActor @Sendable () -> Void)?
  private let request: (@escaping Activity) -> Void

  /// `request` runs its block in the background with `false`, and once more with `true` when the
  /// time is taken back. It may also call it with `true` only, when no time is given.
  init(request: @escaping (@escaping Activity) -> Void) {
    self.request = request
  }

  #if os(iOS)
    convenience init() {
      self.init { activity in
        ProcessInfo.processInfo.performExpiringActivity(
          withReason: "Close the word store", using: activity)
      }
    }
  #endif

  /// Asks for running time until `finish()`, for `seconds` at most. Never blocks the caller.
  func hold(atMost seconds: TimeInterval) {
    let deadline = Date(timeIntervalSinceNow: seconds)
    let hold = Hold()
    request { [self] expired in
      condition.lock()
      defer { condition.unlock() }
      if expired {
        // iOS wants the time back: the waiting call must return at once.
        hold.expired = true
        condition.broadcast()
        return
      }
      while !over, !hold.expired, condition.wait(until: deadline) {}
    }
  }

  /// The keyboard is back: every hold ends, unless the engine is already letting go. A teardown
  /// that has been handed over cannot be called off, and it needs the time until its end.
  func cancel() {
    condition.lock()
    defer { condition.unlock() }
    guard !tearingDown else { return }
    over = true
    condition.broadcast()
  }

  private func engineDone() {
    condition.lock()
    let last = self.last
    self.last = nil
    condition.unlock()
    guard let last else { return finish() }
    DispatchQueue.main.async {
      last()
      self.finish()
    }
  }

  private func finish() {
    condition.lock()
    over = true
    condition.broadcast()
    condition.unlock()
  }

  /// Destroys the program's input context and finishes when the engine has done it, after `last`
  /// has run on the main thread.
  func destroyInputContext(
    using destroy: (@escaping Done, UnsafeMutableRawPointer) -> Void,
    then last: (@MainActor @Sendable () -> Void)? = nil
  ) {
    let done: Done = { context in
      guard let context else { return }
      Unmanaged<EngineRelease>.fromOpaque(context).takeRetainedValue().engineDone()
    }
    condition.lock()
    tearingDown = true
    self.last = last
    condition.unlock()
    destroy(done, Unmanaged.passRetained(self).toOpaque())
  }
}
