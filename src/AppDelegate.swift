import Fcitx
import FcitxIpc
import SwiftUtil
import UIKit

func syncDocumentsToAppGroup() -> Bool {
  guard appGroupAvailable else { return false }
  var changed = false
  var success = true
  for directory in ["data", "config"] {
    let source = documents.appendingPathComponent(directory)
    guard FileManager.default.fileExists(atPath: source.path) else { continue }
    if directory == "data" {
      let rime = source.appendingPathComponent("rime")
      let destination = appGroup.appendingPathComponent("data/rime")
      for item
        in (try? FileManager.default.contentsOfDirectory(
          at: source, includingPropertiesForKeys: nil)) ?? []
      {
        if item.lastPathComponent != "rime" {
          if !sync(
            item,
            appGroup.appendingPathComponent("data").appendingPathComponent(
              item.lastPathComponent), changed: &changed)
          {
            success = false
            FCITX_ERROR("Failed to sync Documents/data/\(item.lastPathComponent)")
          }
          continue
        }
        for item
          in (try? FileManager.default.contentsOfDirectory(
            at: rime, includingPropertiesForKeys: nil)) ?? []
        {
          let name = item.lastPathComponent
          if name == "rime_ice.userdb" || name == "deleted_phrases.tsv"
            || name == userGlossIndexFile
          {
            continue
          }
          if name == userGlossFile,
            FileManager.default.fileExists(atPath: destination.appendingPathComponent(name).path)
          {
            continue
          }
          if !sync(
            item, destination.appendingPathComponent(item.lastPathComponent), changed: &changed)
          {
            success = false
            FCITX_ERROR("Failed to sync Documents/data/rime/\(item.lastPathComponent)")
          }
        }
      }
      continue
    }
    if !sync(source, appGroup.appendingPathComponent(directory), changed: &changed) {
      success = false
      FCITX_ERROR("Failed to sync Documents/\(directory) to App Group")
    }
  }
  let glossIndexed = prepareTinyPYUserGlosses()
  return (success && changed) || glossIndexed
}

private func syncLocale(_ locale: String) {
  mkdirP(appGroupTmp.path)
  try? locale.write(
    to: appGroupTmp.appendingPathComponent("locale"), atomically: true, encoding: .utf8)
}

class AppDelegate: NSObject, UIApplicationDelegate {
  func application(
    _ application: UIApplication,
    didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
  ) -> Bool {
    logPaths()
    // Import files before fcitx scans input methods and reads its configuration.
    let appGroupChanged = syncDocumentsToAppGroup()
    initProfile()
    Task.detached {
      do { _ = try clipboardStore.entries() } catch {
        FCITX_ERROR("Failed to initialize clipboard: \(error)")
      }
    }
    let locale = getLocale()
    setLocale(locale)
    syncLocale(locale)
    startFcitx(
      appBundlePath,
      listKeyboards().map { keyboard in "\(appBundlePath)/PlugIns/\(keyboard).appex/share" }.joined(
        separator: ":"), appGroup.path)
    // The main instance just loaded these files; an existing keyboard may still be stale.
    if appGroupChanged {
      requestReload()
    }
    return true
  }

  func application(
    _ application: UIApplication, configurationForConnecting connectingSceneSession: UISceneSession,
    options: UIScene.ConnectionOptions
  ) -> UISceneConfiguration {
    return UISceneConfiguration(
      name: "Default Configuration", sessionRole: connectingSceneSession.role)
  }

  func application(
    _ application: UIApplication, didDiscardSceneSessions sceneSessions: Set<UISceneSession>
  ) {
  }
}
