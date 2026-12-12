import AppKit
import Foundation

/// Tracks the currently-focused app and how long it has been focused.
/// Produces `focus_switch` events carrying the *previous* app's dwell time.
final class DwellTracker {
    private var lastBundleID: String?
    private var lastName: String?
    private var lastSince: Date

    init(now: Date = Date()) {
        self.lastSince = now
    }

    /// Seconds spent in the current app so far (for periodic dwell ticks).
    func dwellSoFar(now: Date = Date()) -> Int {
        max(0, Int(now.timeIntervalSince(lastSince)))
    }

    var currentBundleID: String? { lastBundleID }

    /// Register a switch to `app`; returns the prior app + its dwell for the event.
    func switchTo(_ app: NSRunningApplication, now: Date = Date())
        -> (prevBundleID: String?, dwell: Int)
    {
        let dwell = max(0, Int(now.timeIntervalSince(lastSince)))
        let prev = lastBundleID
        lastBundleID = app.bundleIdentifier
        lastName = app.localizedName
        lastSince = now
        return (prev, dwell)
    }
}
