import AppKit
import Foundation

/// Observes app activation via NSWorkspace (no TCC permission required).
/// Calls `onActivate` on the main thread for each frontmost-app change.
final class FocusWatcher {
    private let onActivate: (NSRunningApplication) -> Void
    private var token: NSObjectProtocol?

    init(onActivate: @escaping (NSRunningApplication) -> Void) {
        self.onActivate = onActivate
    }

    func start() {
        let nc = NSWorkspace.shared.notificationCenter
        token = nc.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification,
            object: nil, queue: .main
        ) { [weak self] note in
            guard
                let app = note.userInfo?[NSWorkspace.applicationUserInfoKey]
                    as? NSRunningApplication
            else { return }
            self?.onActivate(app)
        }
        // Seed with whatever is frontmost right now.
        if let front = NSWorkspace.shared.frontmostApplication {
            onActivate(front)
        }
    }

    func stop() {
        if let token {
            NSWorkspace.shared.notificationCenter.removeObserver(token)
        }
        token = nil
    }
}
