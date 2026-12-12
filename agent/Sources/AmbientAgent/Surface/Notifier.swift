import UserNotifications

/// Posts simple macOS notifications through UNUserNotificationCenter (the agent is a
/// signed .app, so this works). Using UN instead of `osascript display notification`
/// means these are attributed to AmbientAgent — no more stray "Script Editor"
/// notifications. If notifications aren't authorized they silently no-op (the
/// menubar stays the reliable surface).
enum Notifier {
    static func notify(title: String, message: String) {
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = message
        UNUserNotificationCenter.current().add(
            UNNotificationRequest(identifier: UUID().uuidString,
                                  content: content, trigger: nil))
    }
}
