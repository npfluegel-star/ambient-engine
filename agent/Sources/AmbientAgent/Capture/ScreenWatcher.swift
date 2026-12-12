import AppKit
import CoreGraphics
import Foundation
import ScreenCaptureKit
import Vision

/// Periodically screenshots the frontmost window and runs on-device Vision OCR,
/// emitting `screen_ocr` events with the recognized text. This is the "software
/// context" source for apps that expose no API. Requires Screen Recording.
///
/// All capture + OCR stays on-device; only derived text lands in the store.
final class ScreenWatcher {
    private let onCapture: (String, String?, String?, String?) -> Void
    private let allow: (String?, String?) -> Bool
    private let interval: TimeInterval
    private var timer: Timer?
    private var lastHash = 0
    private var requestedAccess = false

    init(interval: TimeInterval = 25,
         allow: @escaping (String?, String?) -> Bool = { _, _ in true },
         onCapture: @escaping (String, String?, String?, String?) -> Void) {
        self.interval = interval
        self.allow = allow
        self.onCapture = onCapture
    }

    func start() {
        let t = Timer(timeInterval: interval, repeats: true) { [weak self] _ in
            Task { await self?.tick() }
        }
        RunLoop.main.add(t, forMode: .common)
        timer = t
        Task { await tick() }  // also kick once at startup (triggers TCC prompt)
    }

    private func tick() async {
        // Preflight: only attempt capture when Screen Recording is granted. If
        // not, request ONCE and back off — never prompt on every tick.
        guard CGPreflightScreenCaptureAccess() else {
            if !requestedAccess {
                requestedAccess = true
                _ = CGRequestScreenCaptureAccess()
            }
            return
        }

        let front = await MainActor.run(body: { () -> (pid_t, String?)? in
            guard let app = NSWorkspace.shared.frontmostApplication else { return nil }
            return (app.processIdentifier, app.bundleIdentifier)
        })
        guard let (frontPID, frontBundle) = front else { return }
        guard allow(frontBundle, nil) else { return }  // cheap pre-check: pause/app

        guard let content = try? await SCShareableContent.excludingDesktopWindows(
            false, onScreenWindowsOnly: true) else { return }  // throws until granted

        // All on-screen windows of the frontmost app, on ANY display (window
        // capture is display-independent, so this works across monitors).
        let appWindows = content.windows.filter {
            $0.owningApplication?.processID == frontPID
                && $0.frame.width > 100 && $0.frame.height > 100
        }
        func area(_ w: SCWindow) -> CGFloat { w.frame.width * w.frame.height }
        let titled = appWindows.filter { !($0.title?.isEmpty ?? true) }
        // Prefer the window the user is actually focused on (match the AX
        // focused-window title); else the largest titled window; else the
        // largest window at all (covers apps with untitled key windows).
        let focusedTitle = WindowTitleResolver.frontWindowTitle(pid: frontPID)
        let win = titled.first(where: { $0.title == focusedTitle })
            ?? titled.max(by: { area($0) < area($1) })
            ?? appWindows.max(by: { area($0) < area($1) })
        guard let win else { return }
        guard allow(frontBundle, win.title) else { return }  // sensitive-title gate

        let cfg = SCStreamConfiguration()
        cfg.width = Int(win.frame.width)
        cfg.height = Int(win.frame.height)
        let filter = SCContentFilter(desktopIndependentWindow: win)
        guard let image = try? await SCScreenshotManager.captureImage(
            contentFilter: filter, configuration: cfg) else { return }

        let text = Self.ocr(image)
        guard text.count >= 20 else { return }
        let hash = text.hashValue
        guard hash != lastHash else { return }  // skip unchanged screens
        lastHash = hash

        let app = win.owningApplication
        onCapture(text, app?.bundleIdentifier, app?.applicationName, win.title)
    }

    private static func ocr(_ image: CGImage) -> String {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = true
        let handler = VNImageRequestHandler(cgImage: image, options: [:])
        try? handler.perform([request])
        let lines = (request.results ?? [])
            .compactMap { $0.topCandidates(1).first?.string }
        return lines.joined(separator: "\n")
    }
}
