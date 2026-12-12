import AppKit
import UserNotifications

/// Rich, actionable notifications via UNUserNotificationCenter (works now that the
/// agent is a signed .app). Each catch banner carries: Open in Claude · 👍 Useful ·
/// 👎 Not useful (with an inline "why?" text field). Falls back to a plain
/// osascript banner if notification authorization isn't granted.
final class NotificationManager: NSObject, UNUserNotificationCenterDelegate {
    private let center = UNUserNotificationCenter.current()
    private let onOpen: (String) -> Void
    private let onGrade: (String, String, String?) -> Void   // (catchID, verdict, note)
    private var authorized = false

    init(onOpen: @escaping (String) -> Void,
         onGrade: @escaping (String, String, String?) -> Void) {
        self.onOpen = onOpen
        self.onGrade = onGrade
        super.init()
        center.delegate = self

        let open = UNNotificationAction(identifier: "OPEN", title: "Open in Claude",
                                        options: [.foreground])
        let up = UNNotificationAction(identifier: "GRADE_UP", title: "👍 Useful",
                                      options: [])
        let down = UNTextInputNotificationAction(
            identifier: "GRADE_DOWN", title: "👎 Not useful", options: [],
            textInputButtonTitle: "Submit", textInputPlaceholder: "why? (optional)")
        center.setNotificationCategories([UNNotificationCategory(
            identifier: "CATCH", actions: [open, up, down],
            intentIdentifiers: [], options: [])])
        center.requestAuthorization(options: [.alert, .sound, .badge]) { [weak self] ok, err in
            self?.authorized = ok
            self?.log("auth granted=\(ok) err=\(err?.localizedDescription ?? "none")")
        }
        center.getNotificationSettings { s in
            self.log("settings authStatus=\(s.authorizationStatus.rawValue) "
                + "alertStyle=\(s.alertStyle.rawValue) alertSetting=\(s.alertSetting.rawValue)")
        }
    }

    private func log(_ s: String) {
        FileHandle.standardError.write(Data(("[notif] " + s + "\n").utf8))
    }

    func post(catchID: String, headline: String) {
        // Check LIVE authorization each time so it self-heals the moment you enable
        // notifications in System Settings — no agent restart needed.
        center.getNotificationSettings { s in
            let ok = s.authorizationStatus == .authorized
                || s.authorizationStatus == .provisional
            guard ok else {
                self.log("osascript fallback (status=\(s.authorizationStatus.rawValue)): \(headline)")
                Notifier.notify(title: "Ambient", message: headline)
                return
            }
            let content = UNMutableNotificationContent()
            content.title = "Ambient"
            content.body = headline
            content.categoryIdentifier = "CATCH"
            content.userInfo = ["catch_id": catchID]
            self.center.add(UNNotificationRequest(identifier: catchID, content: content,
                                                  trigger: nil)) { err in
                self.log("UN post \(err == nil ? "ok" : "FAILED: \(err!.localizedDescription)"): \(headline)")
            }
        }
    }

    // Show banners even when the agent happens to be active.
    func userNotificationCenter(_ c: UNUserNotificationCenter,
                                willPresent n: UNNotification,
                                withCompletionHandler done: @escaping
                                (UNNotificationPresentationOptions) -> Void) {
        done([.banner, .sound])
    }

    func userNotificationCenter(_ c: UNUserNotificationCenter,
                                didReceive response: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        let info = response.notification.request.content.userInfo
        let id = info["catch_id"] as? String ?? response.notification.request.identifier
        log("didReceive action=\(response.actionIdentifier) catch=\(id)")
        switch response.actionIdentifier {
        case "GRADE_UP":
            onGrade(id, "up", nil)
        case "GRADE_DOWN":
            onGrade(id, "down", (response as? UNTextInputNotificationResponse)?.userText)
        case "OPEN", UNNotificationDefaultActionIdentifier:
            onOpen(id)
        default:
            break
        }
        done()
    }
}
