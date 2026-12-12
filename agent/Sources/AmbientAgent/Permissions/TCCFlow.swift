import ApplicationServices
import Foundation

/// Accessibility (AX) permission helpers.
///
/// NSWorkspace + sleep/wake + idle need NO TCC permission; only reading window
/// *titles* via AX does. The agent never blocks on this — capture degrades to
/// `window_title: null` when AX is untrusted.
enum TCCFlow {
    /// Is the process trusted for Accessibility right now? (No prompt.)
    static func isAXTrusted() -> Bool {
        AXIsProcessTrusted()
    }

    /// Trigger the one-time system prompt to grant Accessibility, if not granted.
    @discardableResult
    static func promptForAX() -> Bool {
        let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
        let options = [key: true] as CFDictionary
        return AXIsProcessTrustedWithOptions(options)
    }
}
