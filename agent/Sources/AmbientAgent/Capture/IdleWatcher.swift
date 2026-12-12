import AppKit
import CoreGraphics
import Foundation

/// Emits coarse activity-state events: user idle, plus system sleep/wake.
/// Idle uses CGEventSource (no TCC); sleep/wake use NSWorkspace notifications.
final class IdleWatcher {
    private let idleThreshold: TimeInterval
    private let onEvent: (EventType) -> Void
    private var timer: Timer?
    private var wasIdle = false
    private var sleepToken: NSObjectProtocol?
    private var wakeToken: NSObjectProtocol?

    // Active heartbeat: emit a content-free `active_tick` every HEARTBEAT_INTERVAL
    // while there's been mouse OR keyboard input within HEARTBEAT_MAX_IDLE — so
    // engaged-but-static work (reading, calls) still registers as active time.
    private let heartbeatInterval: TimeInterval = 60
    private let heartbeatMaxIdle: TimeInterval = 300
    private var lastHeartbeat: Date?

    init(idleThreshold: TimeInterval = 120, onEvent: @escaping (EventType) -> Void) {
        self.idleThreshold = idleThreshold
        self.onEvent = onEvent
    }

    func start() {
        let timer = Timer(timeInterval: 15, repeats: true) { [weak self] _ in
            self?.tick()
        }
        RunLoop.main.add(timer, forMode: .common)
        self.timer = timer

        let nc = NSWorkspace.shared.notificationCenter
        sleepToken = nc.addObserver(
            forName: NSWorkspace.willSleepNotification, object: nil, queue: .main
        ) { [weak self] _ in self?.onEvent(.sleep) }
        wakeToken = nc.addObserver(
            forName: NSWorkspace.didWakeNotification, object: nil, queue: .main
        ) { [weak self] _ in
            self?.wasIdle = false
            self?.onEvent(.wake)
        }
    }

    private func tick() {
        let anyInput = CGEventType(rawValue: ~0)!  // kCGAnyInputEventType
        let idle = CGEventSource.secondsSinceLastEventType(.combinedSessionState,
                                                           eventType: anyInput)
        if idle >= idleThreshold, !wasIdle {
            wasIdle = true
            onEvent(.idle)
        } else if idle < idleThreshold, wasIdle {
            wasIdle = false  // resumed; next real activity event marks the return
        }

        // Heartbeat: you're active (mouse/keyboard within the window) but maybe
        // not generating other events — mark engaged time.
        if idle < heartbeatMaxIdle {
            let now = Date()
            if lastHeartbeat == nil || now.timeIntervalSince(lastHeartbeat!) >= heartbeatInterval {
                lastHeartbeat = now
                onEvent(.activeTick)
            }
        }
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        let nc = NSWorkspace.shared.notificationCenter
        if let sleepToken { nc.removeObserver(sleepToken) }
        if let wakeToken { nc.removeObserver(wakeToken) }
    }
}
