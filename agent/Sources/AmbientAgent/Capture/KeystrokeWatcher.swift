import AppKit
import CoreGraphics
import Foundation
import IOKit.hid

/// Captures typed text via a listen-only keyboard event tap, buffered per
/// focus context and flushed as `keystroke` events.
///
/// Privacy: macOS suppresses delivery of keystrokes typed into *secure* fields
/// (password inputs set EnableSecureEventInput), so those never reach the tap.
/// Requires the Input Monitoring permission.
final class KeystrokeWatcher {
    struct Context { var app: String?; var appName: String?; var title: String? }

    private let onFlush: (String, Context) -> Void
    private let maxBuffer = 4000
    private var buffer = ""
    private var context = Context()
    private var capturing = true  // false when the focused app is denied/paused
    private var tap: CFMachPort?
    private var timer: Timer?

    init(onFlush: @escaping (String, Context) -> Void) {
        self.onFlush = onFlush
    }

    /// Trigger the Input Monitoring permission prompt if undetermined.
    @discardableResult
    func requestPermission() -> Bool {
        IOHIDRequestAccess(kIOHIDRequestTypeListenEvent)
    }

    func start() {
        requestPermission()
        let mask = CGEventMask(1 << CGEventType.keyDown.rawValue)
        let cb: CGEventTapCallBack = { _, _, event, refcon in
            if let refcon {
                Unmanaged<KeystrokeWatcher>.fromOpaque(refcon)
                    .takeUnretainedValue().handle(event)
            }
            return Unmanaged.passUnretained(event)
        }
        guard let tap = CGEvent.tapCreate(
            tap: .cgSessionEventTap, place: .headInsertEventTap,
            options: .listenOnly, eventsOfInterest: mask, callback: cb,
            userInfo: Unmanaged.passUnretained(self).toOpaque())
        else {
            FileHandle.standardError.write(Data(
                "ambient-agent: keystroke tap unavailable — grant Input Monitoring.\n"
                    .utf8))
            return
        }
        self.tap = tap
        let src = CFMachPortCreateRunLoopSource(nil, tap, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), src, .commonModes)
        CGEvent.tapEnable(tap: tap, enable: true)

        let t = Timer(timeInterval: 30, repeats: true) { [weak self] _ in self?.flush() }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    /// Called on focus switch: flush the prior context's buffer, then retarget.
    /// `capturing` is false when the new app is denylisted or capture is paused.
    func setContext(app: String?, appName: String?, title: String?,
                    capturing: Bool = true) {
        flush()
        context = Context(app: app, appName: appName, title: title)
        self.capturing = capturing
        if !capturing { buffer = "" }
    }

    private func handle(_ event: CGEvent) {
        guard capturing, let ns = NSEvent(cgEvent: event) else { return }
        // Skip shortcuts (cmd/ctrl) — not composed text.
        if ns.modifierFlags.contains(.command) || ns.modifierFlags.contains(.control) {
            return
        }
        switch ns.keyCode {
        case 51, 117:  // delete / forward-delete
            if !buffer.isEmpty { buffer.removeLast() }
        case 36, 76:  // return / enter
            buffer.append("\n")
        case 48:  // tab
            buffer.append("\t")
        default:
            if let chars = ns.characters, !chars.isEmpty { buffer.append(chars) }
        }
        if buffer.count >= maxBuffer { flush() }
    }

    func flush() {
        let text = buffer.trimmingCharacters(in: .whitespacesAndNewlines)
        buffer = ""
        guard !text.isEmpty else { return }
        onFlush(text, context)
    }
}
