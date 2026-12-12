import ApplicationServices
import Foundation

/// Reads the frontmost window title of a given process via Accessibility.
/// Returns nil when AX is untrusted or the app exposes no focused-window title.
enum WindowTitleResolver {
    static func frontWindowTitle(pid: pid_t) -> String? {
        guard TCCFlow.isAXTrusted() else { return nil }
        let appElement = AXUIElementCreateApplication(pid)

        var focused: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(
            appElement, kAXFocusedWindowAttribute as CFString, &focused)
        guard err == .success, let window = focused else { return nil }

        var titleRef: CFTypeRef?
        let terr = AXUIElementCopyAttributeValue(
            window as! AXUIElement, kAXTitleAttribute as CFString, &titleRef)
        guard terr == .success, let title = titleRef as? String else { return nil }

        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }
}
